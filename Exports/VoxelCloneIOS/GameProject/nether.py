"""Deterministic compact Nether terrain for the shared voxel streamer."""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Generator

from block_types import (
    AIR,
    BASALT,
    BEDROCK,
    BLACKSTONE,
    CHEST,
    CRIMSON_NYLIUM,
    CRIMSON_STEM,
    GILDED_BLACKSTONE,
    GLOWSTONE,
    GOLD_BLOCK,
    LAVA,
    MAGMA_BLOCK,
    NETHERRACK,
    NETHER_BRICKS,
    NETHER_GOLD_ORE,
    NETHER_PORTAL,
    NETHER_WART_BLOCK,
    OBSIDIAN,
    POLISHED_BLACKSTONE_BRICKS,
    QUARTZ_BLOCK,
    SHROOMLIGHT,
    SOUL_SAND,
    SOUL_SOIL,
    SPAWNER,
    WARPED_NYLIUM,
    WARPED_STEM,
    WARPED_WART_BLOCK,
)
from chunk import Chunk, local_index
from settings import (
    CHUNK_HEIGHT,
    LEGACY_TERRAIN_HEIGHT,
    CHUNK_SIZE_X,
    CHUNK_SIZE_Z,
    HEIGHT_CACHE_SIZE,
    NETHER_BASALT_COLUMN_CHANCE,
    NETHER_BASE_HEIGHT,
    NETHER_BASTION_STARTER_CENTER,
    NETHER_CEILING_START,
    NETHER_FORTRESS_STARTER_CENTER,
    NETHER_FUNGUS_CHANCE,
    NETHER_HEIGHT_VARIATION,
    NETHER_LAVA_COAST_START,
    NETHER_LAVA_FLOOR_MIN,
    NETHER_LAVA_LEVEL,
    NETHER_LAVA_OCEAN_SCALE,
    NETHER_LAVA_OCEAN_THRESHOLD,
    NETHER_PORTAL_CENTER,
    NETHER_PORTAL_SAFE_RADIUS,
    NETHER_SEED_XOR,
    NETHER_STRUCTURE_CACHE_SIZE,
    NETHER_STRUCTURE_CHANCE,
    NETHER_STRUCTURE_GRID_SIZE,
    NETHER_STRUCTURE_MAX_HEIGHT,
    NETHER_STRUCTURE_PORTAL_CLEAR_RADIUS,
    NETHER_STRUCTURE_RADIUS,
    NETHER_STRUCTURES_ENABLED,
    WORLD_SEED,
)
from terrain import (
    EditMapping,
    PerlinNoise2D,
    coordinate_hash,
    coordinate_hash3,
    coordinate_random,
    coordinate_random3,
)


NETHER_GOLD_GRID_SIZE = 8
NETHER_GOLD_VEIN_RADIUS = 2
NETHER_GOLD_MIN_Y = 10
NETHER_GOLD_MAX_Y = min(117, LEGACY_TERRAIN_HEIGHT - 5)
NETHER_BASALT_POOL_GRID_SIZE = 10
NETHER_BASALT_POOL_MAX_RADIUS = 2


@dataclass(frozen=True, slots=True)
class NetherFungusInfo:
    """One deterministic huge-fungus origin shared by adjacent chunks."""

    surface_y: int
    trunk_height: int
    kind: str


@dataclass(frozen=True, slots=True)
class BasaltLavaPoolPlan:
    """One shallow, contained lava pocket on a dry Basalt Deltas shelf."""

    center_x: int
    center_z: int
    lava_y: int
    radius_x: int
    radius_z: int


@dataclass(frozen=True, slots=True)
class NetherStructurePlan:
    """World-space plan for a cross-chunk fortress or bastion."""

    kind: str
    center_x: int
    center_z: int
    base_y: int
    yaw: int
    seed: int
    starter: bool = False

    def rotate(self, dx: int, dz: int) -> tuple[int, int]:
        turn = self.yaw & 3
        if turn == 1:
            return -dz, dx
        if turn == 2:
            return -dx, -dz
        if turn == 3:
            return dz, -dx
        return dx, dz

    @property
    def chest_position(self) -> tuple[int, int, int]:
        if self.kind == "fortress":
            dx, dz, dy = 0, 6, 1
        else:
            dx, dz, dy = 0, 3, 2
        rx, rz = self.rotate(dx, dz)
        return self.center_x + rx, self.base_y + dy, self.center_z + rz

    @property
    def spawner_positions(self) -> tuple[tuple[int, int, int], ...]:
        """Blaze cages in the two accessible end towers of each fortress."""

        if self.kind != "fortress":
            return ()
        positions = []
        for dx, dz in ((-14, 0), (14, 0)):
            rx, rz = self.rotate(dx, dz)
            positions.append((self.center_x + rx, self.base_y + 1, self.center_z + rz))
        return tuple(positions)


@dataclass(frozen=True, slots=True)
class NetherStructureChestInfo:
    """Identity of a loot chest belonging to one generated Nether structure."""

    position: tuple[int, int, int]
    kind: str
    seed: int


class NetherGenerator:
    """Produces a lava-sea cavern with a guaranteed active return portal."""

    def __init__(self, seed: int = WORLD_SEED ^ NETHER_SEED_XOR) -> None:
        self.seed = int(seed)
        self.noise = PerlinNoise2D(self.seed)
        self.detail = PerlinNoise2D(self.seed ^ 0xB4517)
        self.lava_ocean_noise = PerlinNoise2D(self.seed ^ 0x4C415641)

    def _nether_gold_vein_blocks(
        self, cell_x: int, cell_y: int, cell_z: int,
    ) -> tuple[tuple[int, int, int], ...]:
        """Plan a small connected vein in world space, shared by all chunks.

        A sparse 8-block grid covers both the cavern floor and ceiling.  The
        bounded walk crosses cell/chunk boundaries without depending on which
        chunk is generated first; placement still requires actual Netherrack.
        """

        seed = coordinate_hash3(self.seed, cell_x, cell_y, cell_z, 0x601D)
        if seed % 100 >= 35:
            return ()
        size = NETHER_GOLD_GRID_SIZE
        center = (
            cell_x * size + coordinate_hash(seed, 0, 0, 0x11) % size,
            cell_y * size + coordinate_hash(seed, 0, 0, 0x12) % size,
            cell_z * size + coordinate_hash(seed, 0, 0, 0x13) % size,
        )
        if not NETHER_GOLD_MIN_Y <= center[1] <= NETHER_GOLD_MAX_Y:
            return ()
        positions = {center}
        current = center
        directions = (
            (1, 0, 0), (-1, 0, 0), (0, 1, 0),
            (0, -1, 0), (0, 0, 1), (0, 0, -1),
        )
        target_size = 4 + coordinate_hash(seed, 0, 0, 0x14) % 6
        for step in range(32):
            direction = directions[coordinate_hash(seed, step, 0, 0x15) % 6]
            candidate = tuple(current[axis] + direction[axis] for axis in range(3))
            if (
                not NETHER_GOLD_MIN_Y <= candidate[1] <= NETHER_GOLD_MAX_Y
                or any(
                    abs(candidate[axis] - center[axis]) > NETHER_GOLD_VEIN_RADIUS
                    for axis in range(3)
                )
            ):
                continue
            current = candidate
            positions.add(candidate)
            if len(positions) >= target_size:
                break
        return tuple(sorted(positions))

    def biome_name_at(self, world_x: int, world_z: int) -> str:
        """Return one coherent Java-Nether biome for atmosphere and terrain."""

        x, z = int(world_x), int(world_z)
        climate = self.detail.noise(x * 0.010, z * 0.010)
        humidity = self.noise.noise(x * 0.012 + 47.0, z * 0.012 - 31.0)
        if climate < -0.24:
            return "Soul Sand Valley"
        if climate > 0.28:
            return "Basalt Deltas"
        if humidity < -0.18:
            return "Crimson Forest"
        if humidity > 0.22:
            return "Warped Forest"
        return "Nether Wastes"

    @staticmethod
    def _smoothstep(value: float) -> float:
        value = max(0.0, min(1.0, float(value)))
        return value * value * (3.0 - 2.0 * value)

    @staticmethod
    def _inside_portal_safe_area(world_x: int, world_z: int) -> bool:
        portal_x, portal_z = map(int, NETHER_PORTAL_CENTER)
        dx = int(world_x) - portal_x
        dz = int(world_z) - portal_z
        return dx * dx + dz * dz <= NETHER_PORTAL_SAFE_RADIUS ** 2

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def lava_ocean_value(self, world_x: int, world_z: int) -> float:
        """Return the independent broad field separating shelves and lava sea."""

        x, z = int(world_x), int(world_z)
        return self.lava_ocean_noise.noise(
            x * NETHER_LAVA_OCEAN_SCALE + 173.25,
            z * NETHER_LAVA_OCEAN_SCALE - 91.75,
        )

    def is_lava_ocean_column(self, world_x: int, world_z: int) -> bool:
        x, z = int(world_x), int(world_z)
        return bool(
            not self._inside_portal_safe_area(x, z)
            and self.lava_ocean_value(x, z) < NETHER_LAVA_OCEAN_THRESHOLD
        )

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def surface_height(self, world_x: int, world_z: int) -> int:
        """Return the solid floor, including the bottom of deep lava basins."""

        x, z = int(world_x), int(world_z)
        broad = self.noise.noise(x * 0.018, z * 0.018)
        detail = self.detail.noise(x * 0.051 + 31.0, z * 0.051 - 17.0)
        shelf = NETHER_BASE_HEIGHT + broad * NETHER_HEIGHT_VARIATION + detail * 2.0
        shelf = max(NETHER_LAVA_LEVEL + 2, min(NETHER_CEILING_START - 13, shelf))
        if self._inside_portal_safe_area(x, z):
            return int(round(shelf))

        ocean_value = self.lava_ocean_value(x, z)
        if ocean_value < NETHER_LAVA_OCEAN_THRESHOLD:
            depth = self._smoothstep(
                (NETHER_LAVA_OCEAN_THRESHOLD - ocean_value) / 0.22
            )
            shallow_floor = NETHER_LAVA_LEVEL - 1
            floor = (
                shallow_floor * (1.0 - depth)
                + NETHER_LAVA_FLOOR_MIN * depth
                + detail * 0.65
            )
            return max(
                NETHER_LAVA_FLOOR_MIN,
                min(shallow_floor, int(round(floor))),
            )

        if ocean_value < NETHER_LAVA_COAST_START:
            blend = self._smoothstep(
                (NETHER_LAVA_COAST_START - ocean_value)
                / (NETHER_LAVA_COAST_START - NETHER_LAVA_OCEAN_THRESHOLD)
            )
            shelf = shelf * (1.0 - blend) + (NETHER_LAVA_LEVEL + 1.0) * blend
        return max(NETHER_LAVA_LEVEL + 1, int(round(shelf)))

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def ceiling_bottom(self, world_x: int, world_z: int) -> int:
        x, z = int(world_x), int(world_z)
        value = self.noise.noise(x * 0.021 + 88.0, z * 0.021 - 22.0)
        return max(NETHER_CEILING_START - 4, min(LEGACY_TERRAIN_HEIGHT - 4, round(NETHER_CEILING_START + value * 5.0)))

    def surface_block_at(self, world_x: int, world_z: int) -> int:
        """Choose a deterministic exposed-floor palette for each Nether biome."""

        x, z = int(world_x), int(world_z)
        biome = self.biome_name_at(x, z)
        roll = coordinate_hash(self.seed, x, z, 0x5A2FACE) % 100
        if biome == "Soul Sand Valley":
            return SOUL_SAND if roll < 62 else SOUL_SOIL
        if biome == "Basalt Deltas":
            if roll < 56:
                return BASALT
            if roll < 97:
                return BLACKSTONE
            return MAGMA_BLOCK
        if biome == "Warped Forest":
            if roll < 86:
                return WARPED_NYLIUM
            return BLACKSTONE if roll < 92 else NETHERRACK
        if biome == "Crimson Forest":
            if roll < 88:
                return CRIMSON_NYLIUM
            if roll >= 98 and self._near_lava_shore(x, z):
                return MAGMA_BLOCK
            return NETHERRACK
        return MAGMA_BLOCK if roll < 3 and self._near_lava_shore(x, z) else NETHERRACK

    def _near_lava_shore(self, world_x: int, world_z: int) -> bool:
        """Restrict non-Delta magma to the immediate, low lava-sea shoreline."""

        x, z = int(world_x), int(world_z)
        if self._inside_portal_safe_area(x, z):
            return False
        if self.surface_height(x, z) > NETHER_LAVA_LEVEL + 2:
            return False
        return any(
            self.is_lava_ocean_column(x + dx, z + dz)
            for dx, dz in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1),
                           (-2, 0), (2, 0), (0, -2), (0, 2),
                           (-1, -1), (-1, 1), (1, -1), (1, 1))
        )

    @staticmethod
    @lru_cache(maxsize=128)
    def basalt_lava_pool_columns(
        plan: BasaltLavaPoolPlan,
    ) -> tuple[frozenset[tuple[int, int]], frozenset[tuple[int, int]]]:
        """Return connected lava and sealed rim offsets; pools contain 1–13 cells."""

        rx, rz = plan.radius_x, plan.radius_z
        pool = frozenset(
            (dx, dz)
            for dx in range(-rx, rx + 1)
            for dz in range(-rz, rz + 1)
            if (dx / max(1, rx)) ** 2 + (dz / max(1, rz)) ** 2 <= 1.0
        )
        rim = frozenset(
            (x + dx, z + dz)
            for x, z in pool
            for dx, dz in ((-1, 0), (1, 0), (0, -1), (0, 1))
            if (x + dx, z + dz) not in pool
        )
        return pool, rim

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def basalt_lava_pool_plan_for_cell(
        self, cell_x: int, cell_z: int,
    ) -> BasaltLavaPoolPlan | None:
        """Frequent nano/mini pools with space between neighboring basins.

        The existing terrain and structure heights remain authoritative. Pools
        only cut into safe, gently sloping Delta shelves; their own floor/rim
        seals caves, and the final player-edit overlay remains untouched.
        """

        seed = coordinate_hash(self.seed, cell_x, cell_z, 0xB451A7A)
        if seed % 10 == 0:
            return None
        grid = NETHER_BASALT_POOL_GRID_SIZE
        x = cell_x * grid + 3 + coordinate_hash(seed, 0, 0, 0x11) % 4
        z = cell_z * grid + 3 + coordinate_hash(seed, 0, 0, 0x12) % 4
        shapes = ((0, 0), (1, 1), (1, 2), (2, 1), (2, 2))
        rx, rz = shapes[coordinate_hash(seed, 0, 0, 0x13) % len(shapes)]
        provisional = BasaltLavaPoolPlan(x, z, 0, rx, rz)
        pool, rim = self.basalt_lava_pool_columns(provisional)
        columns = pool | rim
        if any(
            self.biome_name_at(x + dx, z + dz) != "Basalt Deltas"
            or self._inside_portal_safe_area(x + dx, z + dz)
            or self.is_lava_ocean_column(x + dx, z + dz)
            for dx, dz in columns
        ):
            return None
        if self.structure_plans_in_bounds(x - rx - 2, x + rx + 2,
                                           z - rz - 2, z + rz + 2):
            return None
        heights = [self.surface_height(x + dx, z + dz) for dx, dz in columns]
        if max(heights) - min(heights) > 2 or min(heights) <= NETHER_LAVA_LEVEL + 2:
            return None
        return BasaltLavaPoolPlan(x, z, min(heights), rx, rz)

    def basalt_lava_pool_plans_in_bounds(
        self, min_x: int, max_x: int, min_z: int, max_z: int,
    ) -> tuple[BasaltLavaPoolPlan, ...]:
        grid = NETHER_BASALT_POOL_GRID_SIZE
        radius = NETHER_BASALT_POOL_MAX_RADIUS + 1
        plans = []
        for cell_x in range((min_x - radius) // grid, (max_x + radius) // grid + 1):
            for cell_z in range((min_z - radius) // grid, (max_z + radius) // grid + 1):
                plan = self.basalt_lava_pool_plan_for_cell(cell_x, cell_z)
                if plan is not None and (
                    min_x - plan.radius_x - 1 <= plan.center_x <= max_x + plan.radius_x + 1
                    and min_z - plan.radius_z - 1 <= plan.center_z <= max_z + plan.radius_z + 1
                ):
                    plans.append(plan)
        return tuple(plans)

    def _near_basalt_lava_pool(self, world_x: int, world_z: int, radius: int = 2) -> bool:
        x, z = int(world_x), int(world_z)
        for plan in self.basalt_lava_pool_plans_in_bounds(x - radius, x + radius,
                                                         z - radius, z + radius):
            pool, _rim = self.basalt_lava_pool_columns(plan)
            if any(abs(x - plan.center_x - dx) <= radius
                   and abs(z - plan.center_z - dz) <= radius for dx, dz in pool):
                return True
        return False

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def fungus_info(self, world_x: int, world_z: int) -> NetherFungusInfo | None:
        """Return a huge crimson/warped fungus rooted at this coordinate."""

        x, z = int(world_x), int(world_z)
        if self._inside_portal_safe_area(x, z):
            return None
        biome = self.biome_name_at(x, z)
        if biome not in ("Crimson Forest", "Warped Forest"):
            return None
        surface = self.surface_height(x, z)
        if surface < NETHER_LAVA_LEVEL:
            return None
        if coordinate_random(self.seed, x, z, 0xF006A5) >= NETHER_FUNGUS_CHANCE:
            return None
        height = 4 + int(coordinate_hash(self.seed, x, z, 0x57E6) % 4)
        if surface + height + 3 >= self.ceiling_bottom(x, z):
            return None
        kind = "warped" if biome == "Warped Forest" else "crimson"
        return NetherFungusInfo(surface, height, kind)

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def mineral_spire_height(self, world_x: int, world_z: int) -> int:
        """Return the shared basalt/quartz formation height at this origin.

        Keep the established origins, density and silhouette. Soul Sand Valley
        uses quartz for these exposed formations; Basalt Deltas uses basalt.
        """

        x, z = int(world_x), int(world_z)
        if self._inside_portal_safe_area(x, z):
            return 0
        biome = self.biome_name_at(x, z)
        if biome == "Basalt Deltas":
            chance = NETHER_BASALT_COLUMN_CHANCE
        elif biome == "Soul Sand Valley":
            chance = NETHER_BASALT_COLUMN_CHANCE * 0.20
        else:
            return 0
        if coordinate_random(self.seed, x, z, 0xBA5A17) >= chance:
            return 0
        if biome == "Basalt Deltas" and self._near_basalt_lava_pool(x, z):
            return 0
        height = 3 + int(coordinate_hash(self.seed, x, z, 0xC01A) % 6)
        visible_base = max(
            self.surface_height(x, z),
            NETHER_LAVA_LEVEL if self.is_lava_ocean_column(x, z) else 0,
        )
        if visible_base + height + 2 >= self.ceiling_bottom(x, z):
            return 0
        return height

    def basalt_spire_height(self, world_x: int, world_z: int) -> int:
        """Return a Basalt Deltas formation origin, excluding quartz valleys."""

        if self.biome_name_at(world_x, world_z) != "Basalt Deltas":
            return 0
        return self.mineral_spire_height(world_x, world_z)

    def quartz_spire_height(self, world_x: int, world_z: int) -> int:
        """Return a Soul Sand Valley quartz formation origin, or zero."""

        if self.biome_name_at(world_x, world_z) != "Soul Sand Valley":
            return 0
        return self.mineral_spire_height(world_x, world_z)

    def _structure_base_y(self, center_x: int, center_z: int) -> int | None:
        offsets = (
            (0, 0), (-16, 0), (16, 0), (0, -16), (0, 16),
            (-12, -12), (12, -12), (-12, 12), (12, 12),
        )
        heights = [self.surface_height(center_x + dx, center_z + dz) for dx, dz in offsets]
        ceilings = [self.ceiling_bottom(center_x + dx, center_z + dz) for dx, dz in offsets]
        base_y = max(NETHER_LAVA_LEVEL + 2, max(heights) + 1)
        if base_y + NETHER_STRUCTURE_MAX_HEIGHT >= min(ceilings):
            return None
        return base_y

    @lru_cache(maxsize=1)
    def starter_structures(self) -> tuple[NetherStructurePlan, ...]:
        """Return guaranteed nearby plans, using the regular structure model."""

        plans: list[NetherStructurePlan] = []
        for kind, center, yaw, salt in (
            ("fortress", NETHER_FORTRESS_STARTER_CENTER, 1, 0xF047),
            ("bastion", NETHER_BASTION_STARTER_CENTER, 3, 0xBA5710),
        ):
            center_x, center_z = map(int, center)
            base_y = self._structure_base_y(center_x, center_z)
            if base_y is None:
                ceiling = self.ceiling_bottom(center_x, center_z)
                base_y = max(
                    NETHER_LAVA_LEVEL + 2,
                    ceiling - NETHER_STRUCTURE_MAX_HEIGHT - 1,
                )
            plans.append(
                NetherStructurePlan(
                    kind,
                    center_x,
                    center_z,
                    base_y,
                    yaw,
                    coordinate_hash(self.seed, center_x, center_z, salt),
                    True,
                )
            )
        return tuple(plans)

    @lru_cache(maxsize=NETHER_STRUCTURE_CACHE_SIZE)
    def structure_plan_for_cell(
        self,
        cell_x: int,
        cell_z: int,
    ) -> NetherStructurePlan | None:
        if not NETHER_STRUCTURES_ENABLED:
            return None
        cx, cz = int(cell_x), int(cell_z)
        if coordinate_random(self.seed, cx, cz, 0x57A0C7) >= NETHER_STRUCTURE_CHANCE:
            return None
        jitter = NETHER_STRUCTURE_GRID_SIZE // 3
        center_x = cx * NETHER_STRUCTURE_GRID_SIZE + NETHER_STRUCTURE_GRID_SIZE // 2
        center_z = cz * NETHER_STRUCTURE_GRID_SIZE + NETHER_STRUCTURE_GRID_SIZE // 2
        center_x += int(coordinate_hash(self.seed, cx, cz, 0x571) % (jitter * 2 + 1)) - jitter
        center_z += int(coordinate_hash(self.seed, cx, cz, 0x572) % (jitter * 2 + 1)) - jitter

        portal_x, portal_z = map(int, NETHER_PORTAL_CENTER)
        if (
            (center_x - portal_x) ** 2 + (center_z - portal_z) ** 2
            < NETHER_STRUCTURE_PORTAL_CLEAR_RADIUS ** 2
        ):
            return None
        for starter in self.starter_structures():
            if (
                (center_x - starter.center_x) ** 2
                + (center_z - starter.center_z) ** 2
                < (NETHER_STRUCTURE_RADIUS * 3) ** 2
            ):
                return None

        samples = (
            (center_x, center_z),
            (center_x - 14, center_z),
            (center_x + 14, center_z),
            (center_x, center_z - 14),
            (center_x, center_z + 14),
        )
        if any(self.is_lava_ocean_column(x, z) for x, z in samples):
            return None
        kind = (
            "bastion"
            if coordinate_hash(self.seed, cx, cz, 0xB45110) & 1
            else "fortress"
        )
        if kind == "bastion" and self.biome_name_at(center_x, center_z) == "Basalt Deltas":
            return None
        heights = [self.surface_height(x, z) for x, z in samples]
        if max(heights) - min(heights) > 8:
            return None
        base_y = self._structure_base_y(center_x, center_z)
        if base_y is None:
            return None
        plan_seed = coordinate_hash(self.seed, cx, cz, 0x5EED)
        return NetherStructurePlan(
            kind,
            center_x,
            center_z,
            base_y,
            int(plan_seed & 3),
            plan_seed,
            False,
        )

    def structure_plans_in_bounds(
        self,
        min_x: int,
        max_x: int,
        min_z: int,
        max_z: int,
    ) -> tuple[NetherStructurePlan, ...]:
        if not NETHER_STRUCTURES_ENABLED:
            return ()
        radius = NETHER_STRUCTURE_RADIUS
        plans: list[NetherStructurePlan] = []
        for starter in self.starter_structures():
            if (
                min_x - radius <= starter.center_x <= max_x + radius
                and min_z - radius <= starter.center_z <= max_z + radius
            ):
                plans.append(starter)
        cell_min_x = math.floor((min_x - radius) / NETHER_STRUCTURE_GRID_SIZE) - 1
        cell_max_x = math.floor((max_x + radius) / NETHER_STRUCTURE_GRID_SIZE) + 1
        cell_min_z = math.floor((min_z - radius) / NETHER_STRUCTURE_GRID_SIZE) - 1
        cell_max_z = math.floor((max_z + radius) / NETHER_STRUCTURE_GRID_SIZE) + 1
        for cell_x in range(cell_min_x, cell_max_x + 1):
            for cell_z in range(cell_min_z, cell_max_z + 1):
                plan = self.structure_plan_for_cell(cell_x, cell_z)
                if plan is None:
                    continue
                if (
                    min_x - radius <= plan.center_x <= max_x + radius
                    and min_z - radius <= plan.center_z <= max_z + radius
                ):
                    plans.append(plan)
        unique = {(plan.kind, plan.center_x, plan.center_z): plan for plan in plans}
        return tuple(
            sorted(
                unique.values(),
                key=lambda plan: (plan.center_x, plan.center_z, plan.kind),
            )
        )

    def nearest_structure_center(
        self,
        world_x: int,
        world_z: int,
        max_distance: int = NETHER_STRUCTURE_GRID_SIZE * 2,
    ) -> tuple[str, int, int] | None:
        x, z = int(world_x), int(world_z)
        plans = self.structure_plans_in_bounds(
            x - max_distance,
            x + max_distance,
            z - max_distance,
            z + max_distance,
        )
        if not plans:
            return None
        plan = min(
            plans,
            key=lambda item: (item.center_x - x) ** 2 + (item.center_z - z) ** 2,
        )
        if (plan.center_x - x) ** 2 + (plan.center_z - z) ** 2 > max_distance ** 2:
            return None
        return plan.kind, plan.center_x, plan.center_z

    def structure_chest_at(
        self,
        world_x: int,
        y: int,
        world_z: int,
    ) -> NetherStructureChestInfo | None:
        position = (int(world_x), int(y), int(world_z))
        for plan in self.structure_plans_in_bounds(
            position[0], position[0], position[2], position[2]
        ):
            if plan.chest_position == position:
                return NetherStructureChestInfo(position, plan.kind, plan.seed)
        return None

    def structure_spawners_in_bounds(
        self,
        min_x: int,
        max_x: int,
        min_z: int,
        max_z: int,
    ) -> tuple[dict[str, object], ...]:
        """Describe generated cages whose block centres lie in these bounds.

        Consumers must also check the loaded world block is still ``SPAWNER``:
        saved player edits may have removed a cage or replaced it with a build.
        This pure plan lookup never modifies or overrides those edits.
        """

        spawners = []
        for plan in self.structure_plans_in_bounds(min_x, max_x, min_z, max_z):
            for position in plan.spawner_positions:
                x, _y, z = position
                if min_x <= x <= max_x and min_z <= z <= max_z:
                    spawners.append({
                        "position": position,
                        "mob_type": "blaze",
                        "seed": coordinate_hash(plan.seed, x, z, 0x5A4A),
                    })
        return tuple(sorted(spawners, key=lambda item: item["position"]))

    def nearest_village_center(self, *_args, **_kwargs) -> None:
        return None

    @staticmethod
    def portal_base_y() -> int:
        # The center region is rebuilt as a fixed safe platform at this level.
        return NETHER_BASE_HEIGHT + 2

    def spawn_position(self) -> tuple[float, float, float]:
        px, pz = NETHER_PORTAL_CENTER
        return float(px) + 0.5, float(self.portal_base_y() + 1), float(pz) + 4.5

    @staticmethod
    def _world_position(
        plan: NetherStructurePlan,
        dx: int,
        dz: int,
    ) -> tuple[int, int]:
        rx, rz = plan.rotate(dx, dz)
        return plan.center_x + rx, plan.center_z + rz

    def _support_structure_column(
        self,
        plan: NetherStructurePlan,
        dx: int,
        dz: int,
        block_id: int,
        set_block: Callable[..., None],
    ) -> None:
        wx, wz = self._world_position(plan, dx, dz)
        terrain_y = self.surface_height(wx, wz)
        support_start = max(1, min(terrain_y + 1, plan.base_y))
        for y in range(support_start, plan.base_y):
            set_block(wx, y, wz, block_id)

    def _place_fortress(
        self,
        plan: NetherStructurePlan,
        set_block: Callable[..., None],
        clear_block: Callable[[int, int, int], None],
    ) -> None:
        base = plan.base_y

        # Two bridge axes form a traversable fortress crossing.  Each chunk runs
        # this same world-space template and keeps only its local slice.
        walkway: set[tuple[int, int]] = set()
        for dx in range(-18, 19):
            for dz in range(-3, 4):
                walkway.add((dx, dz))
        for dx in range(-3, 4):
            for dz in range(-14, 15):
                walkway.add((dx, dz))
        for dx, dz in sorted(walkway):
            wx, wz = self._world_position(plan, dx, dz)
            set_block(wx, base, wz, NETHER_BRICKS)
            for y in range(base + 1, base + 6):
                clear_block(wx, y, wz)
            if (abs(dz) == 3 and abs(dx) > 3) or (abs(dx) == 3 and abs(dz) > 3):
                set_block(wx, base + 1, wz, NETHER_BRICKS)

        for dx in range(-18, 19, 6):
            for dz in (-2, 2):
                self._support_structure_column(plan, dx, dz, NETHER_BRICKS, set_block)
        for dz in range(-12, 13, 6):
            for dx in (-2, 2):
                self._support_structure_column(plan, dx, dz, NETHER_BRICKS, set_block)

        # Arches and hollow endpoint towers give the crossing its distinctive
        # Nether-fortress silhouette without requiring entity-heavy templates.
        for arch_x in (-8, 8):
            for dz in (-3, 3):
                wx, wz = self._world_position(plan, arch_x, dz)
                for y in range(base + 1, base + 5):
                    set_block(wx, y, wz, NETHER_BRICKS)
            for dz in range(-3, 4):
                wx, wz = self._world_position(plan, arch_x, dz)
                set_block(wx, base + 5, wz, NETHER_BRICKS)

        for tower_x, tower_z in ((14, 0), (-14, 0), (0, 10), (0, -10)):
            for dx in range(-3, 4):
                for dz in range(-3, 4):
                    wx, wz = self._world_position(plan, tower_x + dx, tower_z + dz)
                    set_block(wx, base, wz, NETHER_BRICKS)
                    if abs(dx) == 3 or abs(dz) == 3:
                        for y in range(base + 1, base + 8):
                            set_block(wx, y, wz, NETHER_BRICKS)
                    else:
                        for y in range(base + 1, base + 8):
                            clear_block(wx, y, wz)
                    set_block(wx, base + 8, wz, NETHER_BRICKS)
                    if abs(dx) == 3 and abs(dz) == 3:
                        set_block(wx, base + 9, wz, NETHER_BRICKS)
            if tower_x:
                door_x = tower_x - 3 if tower_x > 0 else tower_x + 3
                door_z = tower_z
            else:
                door_x = tower_x
                door_z = tower_z - 3 if tower_z > 0 else tower_z + 3
            wx, wz = self._world_position(plan, door_x, door_z)
            for y in range(base + 1, base + 4):
                clear_block(wx, y, wz)
            lamp_x, lamp_z = self._world_position(plan, tower_x, tower_z)
            set_block(lamp_x, base + 7, lamp_z, GLOWSTONE)

        for spawner_x, spawner_y, spawner_z in plan.spawner_positions:
            set_block(spawner_x, spawner_y, spawner_z, SPAWNER)

        chest_x, chest_y, chest_z = plan.chest_position
        set_block(chest_x, chest_y, chest_z, CHEST, plan.yaw)

    def _place_bastion(
        self,
        plan: NetherStructurePlan,
        set_block: Callable[..., None],
        clear_block: Callable[[int, int, int], None],
    ) -> None:
        base = plan.base_y

        # A blackstone courtyard and deliberately damaged ramparts mirror the
        # dense, irregular silhouette of a bastion remnant.
        for dx in range(-9, 10):
            for dz in range(-8, 9):
                wx, wz = self._world_position(plan, dx, dz)
                floor_block = (
                    POLISHED_BLACKSTONE_BRICKS
                    if (dx * 3 + dz * 5 + plan.seed) % 7 == 0
                    else BLACKSTONE
                )
                # Fill the whole footprint down to natural ground. The old
                # five one-block supports left the courtyard standing on legs.
                self._support_structure_column(plan, dx, dz, BLACKSTONE, set_block)
                set_block(wx, base, wz, floor_block)
                for y in range(base + 1, base + 12):
                    clear_block(wx, y, wz)

        # A broad entrance stair grows out of the solid foundation and meets
        # uneven terrain without changing the courtyard/chest coordinates.
        for step in range(1, NETHER_STRUCTURE_RADIUS - 8):
            dz = -8 - step
            stair_y = base - step
            if stair_y < 1:
                break
            for dx in range(-2, 3):
                wx, wz = self._world_position(plan, dx, dz)
                ground = self.surface_height(wx, wz)
                if ground < stair_y:
                    for y in range(ground + 1, stair_y + 1):
                        set_block(wx, y, wz, BLACKSTONE)
                # Clear room to walk along the stair, even through a small
                # shelf rise or a preexisting huge-fungus trunk.
                for y in range(max(stair_y, ground) + 1, max(stair_y, ground) + 4):
                    clear_block(wx, y, wz)

        for dx in range(-9, 10):
            for dz in range(-8, 9):
                if abs(dx) != 9 and abs(dz) != 8:
                    continue
                entrance = dz == -8 and abs(dx) <= 1
                wall_height = 5 + int(coordinate_hash(plan.seed, dx, dz, 0xA11) % 3)
                wx, wz = self._world_position(plan, dx, dz)
                for dy in range(1, wall_height + 1):
                    if entrance and dy <= 3:
                        continue
                    if dy > 3 and coordinate_hash(plan.seed, dx, dz, dy) % 13 == 0:
                        continue
                    material = (
                        GILDED_BLACKSTONE
                        if coordinate_hash(plan.seed, dx, dz, 0x61D + dy) % 31 == 0
                        else POLISHED_BLACKSTONE_BRICKS
                    )
                    set_block(wx, base + dy, wz, material)
                if not entrance and (dx + dz) & 1 == 0:
                    set_block(wx, base + wall_height + 1, wz, BLACKSTONE)

        # Four corner towers remain hollow and lit, providing accessible rooms
        # while the seeded rampart gaps keep the silhouette appropriately ruined.
        for tower_x, tower_z in ((-7, -6), (7, -6), (-7, 6), (7, 6)):
            for dx in range(-2, 3):
                for dz in range(-2, 3):
                    wx, wz = self._world_position(plan, tower_x + dx, tower_z + dz)
                    shell = abs(dx) == 2 or abs(dz) == 2
                    for dy in range(1, 10):
                        if shell:
                            material = (
                                POLISHED_BLACKSTONE_BRICKS
                                if (dx + dz + dy) % 3
                                else BLACKSTONE
                            )
                            set_block(wx, base + dy, wz, material)
                        else:
                            clear_block(wx, base + dy, wz)
                    set_block(wx, base + 10, wz, BLACKSTONE)
            wx, wz = self._world_position(plan, tower_x, tower_z)
            set_block(wx, base + 9, wz, GLOWSTONE)

        # Inner treasure room with a real generated chest and block-world gold
        # accents; interaction resolves its loot through structure_chest_at().
        keep_z = 2
        for dx in range(-4, 5):
            for dz in range(-3, 4):
                wx, wz = self._world_position(plan, dx, keep_z + dz)
                set_block(wx, base + 1, wz, POLISHED_BLACKSTONE_BRICKS)
                for dy in range(2, 8):
                    if abs(dx) == 4 or abs(dz) == 3:
                        set_block(wx, base + dy, wz, BLACKSTONE)
                    else:
                        clear_block(wx, base + dy, wz)
                set_block(wx, base + 8, wz, POLISHED_BLACKSTONE_BRICKS)
        for dx in (-1, 0, 1):
            wx, wz = self._world_position(plan, dx, keep_z - 3)
            for dy in range(2, 5):
                clear_block(wx, base + dy, wz)
        for dx, dz, block_id in (
            (-1, keep_z + 1, GILDED_BLACKSTONE),
            (1, keep_z + 1, GILDED_BLACKSTONE),
            (0, keep_z + 2, GOLD_BLOCK),
        ):
            wx, wz = self._world_position(plan, dx, dz)
            set_block(wx, base + 2, wz, block_id)

        chest_x, chest_y, chest_z = plan.chest_position
        set_block(chest_x, chest_y, chest_z, CHEST, plan.yaw)

    def generate_chunk_job(
        self,
        chunk_x: int,
        chunk_z: int,
        modifications: EditMapping | None = None,
    ) -> Generator[None, None, Chunk]:
        cx, cz = int(chunk_x), int(chunk_z)
        blocks = bytearray(CHUNK_SIZE_X * CHUNK_HEIGHT * CHUNK_SIZE_Z)
        rotations = bytearray(len(blocks))
        origin_x = cx * CHUNK_SIZE_X
        origin_z = cz * CHUNK_SIZE_Z

        def set_local(
            lx: int,
            y: int,
            lz: int,
            block_id: int,
            rotation: int = 0,
            *,
            replace: bool = True,
        ) -> None:
            if not (0 <= lx < CHUNK_SIZE_X and 0 <= y < LEGACY_TERRAIN_HEIGHT and 0 <= lz < CHUNK_SIZE_Z):
                return
            index = local_index(lx, y, lz)
            if not replace and blocks[index] != AIR:
                return
            blocks[index] = int(block_id) & 0xFF
            rotations[index] = int(rotation) & 3

        def set_world(
            wx: int,
            y: int,
            wz: int,
            block_id: int,
            rotation: int = 0,
            *,
            replace: bool = True,
        ) -> None:
            set_local(
                wx - origin_x,
                y,
                wz - origin_z,
                block_id,
                rotation,
                replace=replace,
            )

        def clear_world(wx: int, y: int, wz: int) -> None:
            if y > 0:
                set_world(wx, y, wz, AIR)

        # Cavern floor, broad lava basins and bedrock ceiling.
        for lx in range(CHUNK_SIZE_X):
            wx = origin_x + lx
            for lz in range(CHUNK_SIZE_Z):
                wz = origin_z + lz
                floor = self.surface_height(wx, wz)
                ceiling = self.ceiling_bottom(wx, wz)
                ocean = self.is_lava_ocean_column(wx, wz)
                column = local_index(lx, 0, lz)
                blocks[column] = BEDROCK
                for y in range(1, floor + 1):
                    # Keep dry shelf caves, but never hollow the thin bottom
                    # beneath a deep lava ocean.
                    if (
                        not ocean
                        and y > 4
                        and y < floor - 2
                        and coordinate_random3(self.seed, wx, y, wz, 0xCA7E) < 0.012
                    ):
                        continue
                    blocks[column + y] = NETHERRACK
                blocks[column + floor] = self.surface_block_at(wx, wz)
                if ocean:
                    for y in range(floor + 1, NETHER_LAVA_LEVEL + 1):
                        blocks[column + y] = LAVA
                for y in range(ceiling, LEGACY_TERRAIN_HEIGHT - 1):
                    blocks[column + y] = NETHERRACK
                if self.biome_name_at(wx, wz) == "Basalt Deltas":
                    blocks[column + ceiling] = (
                        BASALT
                        if coordinate_hash(self.seed, wx, wz, 0xCE111) & 1
                        else BLACKSTONE
                    )
                blocks[column + LEGACY_TERRAIN_HEIGHT - 1] = BEDROCK
            yield

        # Scan neighboring vein origins as well as this chunk's cells, so a
        # single vein is never clipped at a positive or negative chunk seam.
        # Subsequent structures and saved edits retain final authority.
        grid = NETHER_GOLD_GRID_SIZE
        radius = NETHER_GOLD_VEIN_RADIUS
        cell_min_x = (origin_x - radius) // grid
        cell_max_x = (origin_x + CHUNK_SIZE_X - 1 + radius) // grid
        cell_min_z = (origin_z - radius) // grid
        cell_max_z = (origin_z + CHUNK_SIZE_Z - 1 + radius) // grid
        for cell_x in range(cell_min_x, cell_max_x + 1):
            for cell_z in range(cell_min_z, cell_max_z + 1):
                for cell_y in range(NETHER_GOLD_MIN_Y // grid, NETHER_GOLD_MAX_Y // grid + 1):
                    for wx, y, wz in self._nether_gold_vein_blocks(cell_x, cell_y, cell_z):
                        lx, lz = wx - origin_x, wz - origin_z
                        if 0 <= lx < CHUNK_SIZE_X and 0 <= lz < CHUNK_SIZE_Z:
                            index = local_index(lx, y, lz)
                            if blocks[index] == NETHERRACK:
                                blocks[index] = NETHER_GOLD_ORE
                yield

        # Ceiling glowstone remains a shared Nether feature in every biome.
        for lx in range(CHUNK_SIZE_X):
            wx = origin_x + lx
            for lz in range(CHUNK_SIZE_Z):
                wz = origin_z + lz
                ceiling = self.ceiling_bottom(wx, wz)
                if coordinate_random(self.seed, wx, wz, 0x6107) < 0.018:
                    for dy in range(1, 1 + int(coordinate_hash(self.seed, wx, wz, 0x6108) % 3)):
                        set_local(lx, ceiling - dy, lz, GLOWSTONE)
            yield

        # Basalt Delta clusters and rarer Soul Sand Valley quartz formations
        # scan expanded origins so neither feature clips at a chunk seam.
        spire_radius = 2
        for root_x in range(
            origin_x - spire_radius,
            origin_x + CHUNK_SIZE_X + spire_radius,
        ):
            for root_z in range(
                origin_z - spire_radius,
                origin_z + CHUNK_SIZE_Z + spire_radius,
            ):
                root_height = self.mineral_spire_height(root_x, root_z)
                if not root_height:
                    continue
                for dx in range(-spire_radius, spire_radius + 1):
                    for dz in range(-spire_radius, spire_radius + 1):
                        distance = abs(dx) + abs(dz)
                        if distance > spire_radius + 1:
                            continue
                        wx, wz = root_x + dx, root_z + dz
                        column_height = root_height - distance * 2
                        column_height -= int(
                            coordinate_hash(self.seed, wx, wz, 0x5A1) & 1
                        )
                        if column_height <= 0:
                            continue
                        floor = self.surface_height(wx, wz)
                        visible_base = max(
                            floor,
                            NETHER_LAVA_LEVEL
                            if self.is_lava_ocean_column(wx, wz)
                            else floor,
                        )
                        top = min(
                            self.ceiling_bottom(wx, wz) - 2,
                            visible_base + column_height,
                        )
                        # Resolve the destination biome, not only the root:
                        # a neighboring Delta cluster must never put basalt
                        # across the boundary into a Soul Sand Valley.
                        material = (
                            QUARTZ_BLOCK
                            if self.biome_name_at(wx, wz) == "Soul Sand Valley"
                            else BASALT
                        )
                        for y in range(floor + 1, top + 1):
                            set_world(wx, y, wz, material)
                        if material == BASALT and coordinate_hash(self.seed, wx, wz, 0xB1AC) % 5 == 0:
                            set_world(wx, top, wz, BLACKSTONE)
            yield

        # Huge fungi use the same expanded-origin contract as Overworld trees.
        fungus_radius = 3
        for root_x in range(
            origin_x - fungus_radius,
            origin_x + CHUNK_SIZE_X + fungus_radius,
        ):
            for root_z in range(
                origin_z - fungus_radius,
                origin_z + CHUNK_SIZE_Z + fungus_radius,
            ):
                info = self.fungus_info(root_x, root_z)
                if info is None:
                    continue
                stem = WARPED_STEM if info.kind == "warped" else CRIMSON_STEM
                wart = (
                    WARPED_WART_BLOCK
                    if info.kind == "warped"
                    else NETHER_WART_BLOCK
                )
                crown_y = info.surface_y + info.trunk_height
                for dy, layer_radius in ((-1, 2), (0, 3), (1, 2)):
                    for dx in range(-layer_radius, layer_radius + 1):
                        for dz in range(-layer_radius, layer_radius + 1):
                            if dx * dx + dz * dz > layer_radius * layer_radius + 1:
                                continue
                            set_world(
                                root_x + dx,
                                crown_y + dy,
                                root_z + dz,
                                wart,
                                replace=False,
                            )
                            if (
                                dy == -1
                                and abs(dx) + abs(dz) >= 2
                                and coordinate_hash(
                                    info.surface_y,
                                    root_x + dx,
                                    root_z + dz,
                                    0x511,
                                )
                                % 23
                                == 0
                            ):
                                set_world(
                                    root_x + dx,
                                    crown_y + dy,
                                    root_z + dz,
                                    SHROOMLIGHT,
                                )
                for y in range(info.surface_y + 1, crown_y + 1):
                    set_world(root_x, y, root_z, stem)
            yield

        # Small Delta pockets are cut after mineral formations, so adjoining
        # spires cannot overwrite the visible lava. A solid bed and cardinal
        # rim keep every source contained, including across chunk boundaries.
        for pool_plan in self.basalt_lava_pool_plans_in_bounds(
            origin_x, origin_x + CHUNK_SIZE_X - 1,
            origin_z, origin_z + CHUNK_SIZE_Z - 1,
        ):
            pool, rim = self.basalt_lava_pool_columns(pool_plan)
            for dx, dz in sorted(pool | rim):
                wx, wz = pool_plan.center_x + dx, pool_plan.center_z + dz
                set_world(wx, pool_plan.lava_y - 1, wz, BASALT)
                if (dx, dz) in pool:
                    set_world(wx, pool_plan.lava_y, wz, LAVA)
                    for y in range(pool_plan.lava_y + 1, self.ceiling_bottom(wx, wz) - 2):
                        clear_world(wx, y, wz)
                else:
                    set_world(wx, pool_plan.lava_y, wz, BLACKSTONE)
            yield

        # Structures clear vegetation after it is placed, but the fixed portal
        # and explicit edit overlay below still have final authority.
        plans = self.structure_plans_in_bounds(
            origin_x,
            origin_x + CHUNK_SIZE_X - 1,
            origin_z,
            origin_z + CHUNK_SIZE_Z - 1,
        )
        for plan in plans:
            if plan.kind == "fortress":
                self._place_fortress(plan, set_world, clear_world)
            else:
                self._place_bastion(plan, set_world, clear_world)
            yield

        # Guaranteed active portal and safe platform around dimension spawn.
        portal_x, portal_z = map(int, NETHER_PORTAL_CENTER)
        base = self.portal_base_y()
        if (
            origin_x - 8 <= portal_x <= origin_x + CHUNK_SIZE_X + 8
            and origin_z - 8 <= portal_z <= origin_z + CHUNK_SIZE_Z + 8
        ):
            for dx in range(-6, 7):
                for dz in range(-6, 7):
                    if dx * dx + dz * dz > 42:
                        continue
                    wx, wz = portal_x + dx, portal_z + dz
                    for y in range(1, base):
                        set_world(wx, y, wz, NETHERRACK)
                    set_world(wx, base, wz, NETHER_BRICKS if abs(dx) <= 3 and abs(dz) <= 3 else NETHERRACK)
                    for y in range(base + 1, min(LEGACY_TERRAIN_HEIGHT - 1, base + 8)):
                        set_world(wx, y, wz, AIR)
            # Four-wide outer frame in the X/Y plane at z=0.
            for fy in range(5):
                set_world(portal_x - 2, base + 1 + fy, portal_z, OBSIDIAN)
                set_world(portal_x + 1, base + 1 + fy, portal_z, OBSIDIAN)
            for fx in (-1, 0):
                set_world(portal_x + fx, base + 1, portal_z, OBSIDIAN)
                set_world(portal_x + fx, base + 5, portal_z, OBSIDIAN)
                for fy in (2, 3, 4):
                    set_world(portal_x + fx, base + fy, portal_z, NETHER_PORTAL)
            yield

        if modifications:
            for (wx, y, wz), (block_id, rotation) in modifications.items():
                lx = int(wx) - origin_x
                lz = int(wz) - origin_z
                if 0 <= lx < CHUNK_SIZE_X and 0 <= int(y) < CHUNK_HEIGHT and 0 <= lz < CHUNK_SIZE_Z:
                    # Saved/player blocks may use the enlarged build height;
                    # the natural roof and all generated features stay below 64.
                    index = local_index(lx, int(y), lz)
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
