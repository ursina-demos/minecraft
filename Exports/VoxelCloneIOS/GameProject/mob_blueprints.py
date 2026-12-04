"""Creature stats and their original block-built shapes."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Final

import creature_shapes as shapes

RGBA = tuple[float, float, float, float]


@dataclass(frozen=True, slots=True)
class BoxPart:
    name: str
    center: tuple[float, float, float]
    size: tuple[float, float, float]
    color: RGBA


@dataclass(frozen=True, slots=True)
class MobBlueprint:
    key: str
    display_name: str
    parts: tuple[BoxPart, ...]
    scale: float
    speed: float
    hostile: bool = False
    village_bound: bool = False
    spawn_weight: float = 1.0
    preferred_biomes: tuple[str, ...] = ()
    leg_cutoff: float = 0.72
    eye_height: float = 1.25
    max_health: int = 10
    cave_spawn: bool = False
    burns_in_daylight: bool = False


def c(hex_value: int) -> RGBA:
    return (
        ((hex_value >> 16) & 255) / 255.0,
        ((hex_value >> 8) & 255) / 255.0,
        (hex_value & 255) / 255.0,
        1.0,
    )


def part(name: str, center: tuple[float, float, float], size: tuple[float, float, float], color: int) -> BoxPart:
    return BoxPart(name, center, size, c(color))


def pieces(sheet):
    return tuple(part(*entry) for entry in sheet)


COW = MobBlueprint(
    'cow', 'Cow', pieces(shapes.grazer(1.25, .79, 1.24, 0x9E7360, 0x4D6C72, 0xDBC298, 'cow')), 1.25, 1.08,
    spawn_weight=1.35, preferred_biomes=('Plains', 'Forest', 'Meadow'), max_health=14,
)

PIG = MobBlueprint(
    'pig', 'Pig', pieces(shapes.grazer(.93, .73, 1.06, 0xC78170, 0x8B5357, 0xF5C78F, 'pig')), 1.12, 1.04,
    spawn_weight=1.25, preferred_biomes=('Plains', 'Forest', 'Meadow'), max_health=10,
)

SHEEP = MobBlueprint(
    'sheep', 'Sheep', pieces(shapes.grazer(1.21, .94, 1.18, 0xD5C9AE, 0x9FAEAF, 0x77665F, 'sheep')), 1.18, 1.0,
    spawn_weight=1.15, preferred_biomes=('Plains', 'Snowy Plains', 'Meadow'), max_health=10,
)

CHICKEN = MobBlueprint(
    'chicken', 'Chicken', pieces(shapes.fledgling()), 0.88, 1.18,
    spawn_weight=0.95, preferred_biomes=('Plains', 'Forest', 'Meadow'), leg_cutoff=0.48, eye_height=1.18, max_health=4,
)

WOLF = MobBlueprint(
    'wolf', 'Wolf', pieces(shapes.grazer(.97, .44, .99, 0x758993, 0x48576C, 0xC8B99B, 'wolf')), 1.02, 1.45,
    spawn_weight=0.48, preferred_biomes=('Forest', 'Taiga', 'Snowy Plains'), max_health=12,
)

CAT = MobBlueprint(
    'cat', 'Cat', pieces(shapes.grazer(.68, .34, .77, 0xDBA376, 0x765868, 0xF2CF9F, 'cat')), 0.82, 1.55,
    village_bound=True, spawn_weight=0.34, preferred_biomes=('Plains',), leg_cutoff=0.5, eye_height=0.96, max_health=6,
)

VILLAGER = MobBlueprint(
    'villager', 'Villager', pieces(shapes.walker(1.90, .91, 0x527F77, 0xC68950, 0xCFA683)), 1.02, 1.02,
    village_bound=True, spawn_weight=1.0, preferred_biomes=('Plains', 'Forest', 'Taiga', 'Desert'), leg_cutoff=0.42, eye_height=1.78, max_health=20,
)

ZOMBIE = MobBlueprint(
    'zombie', 'Zombie', pieces(shapes.walker(1.82, .91, 0x5D7361, 0x9F895F, 0xA7C28B)), 1.05, 1.46,
    hostile=True, spawn_weight=0.55, leg_cutoff=0.86, eye_height=1.82, max_health=20, cave_spawn=True, burns_in_daylight=True,
)

SKELETON = MobBlueprint(
    'skeleton', 'Skeleton', pieces(shapes.walker(1.85, .79, 0x98A6AB, 0x697489, 0xE2D7BE)), 1.05, 1.56,
    hostile=True, spawn_weight=0.42, leg_cutoff=0.88, eye_height=1.82, max_health=16, cave_spawn=True, burns_in_daylight=True,
)

CREEPER = MobBlueprint(
    'creeper', 'Creeper', pieces(shapes.walker(1.68, .86, 0x4D8571, 0xC8A266, 0x87A16E, crest=True)), 1.04, 1.38,
    hostile=True, spawn_weight=0.48, leg_cutoff=0.5, eye_height=1.72, max_health=20, cave_spawn=True,
)

ENDERMAN = MobBlueprint(
    'enderman', 'Enderman', pieces(shapes.sentinel()), 1.0, 1.72,
    hostile=True, spawn_weight=0.22, leg_cutoff=1.82, eye_height=2.55, max_health=40, cave_spawn=True,
)

PIGLIN = MobBlueprint(
    'piglin', 'Piglin', pieces(shapes.walker(1.68, .98, 0xA66F51, 0xBD9059, 0xCE9972, crest=True)), 1.0, 1.38,
    spawn_weight=0.72, leg_cutoff=0.88, eye_height=1.8, max_health=16,
)

ZOMBIFIED_PIGLIN = MobBlueprint(
    'zombified_piglin', 'Zombified Piglin', pieces(shapes.walker(1.68, .98, 0x717951, 0xC08B62, 0xA2A377, crest=True)), 1.0, 1.34,
    spawn_weight=0.58, leg_cutoff=0.88, eye_height=1.8, max_health=20,
)

HOGLIN = MobBlueprint(
    'hoglin', 'Hoglin', pieces(shapes.grazer(1.27, 1.03, 1.63, 0x99624C, 0xB18357, 0x553F46, 'hoglin')), 1.05, 1.42,
    hostile=True, spawn_weight=0.55, leg_cutoff=0.76, eye_height=1.34, max_health=40,
)

ZOGLIN = MobBlueprint(
    'zoglin', 'Zoglin', pieces(shapes.grazer(1.27, 1.03, 1.63, 0x818066, 0xA0AA88, 0x594E5A, 'zoglin')), 1.05, 1.48,
    hostile=True, spawn_weight=0.22, leg_cutoff=0.76, eye_height=1.34, max_health=40,
)

MAGMA_CUBE = MobBlueprint(
    'magma_cube', 'Magma Cube', pieces(shapes.geode()), 0.98, 1.26,
    hostile=True, spawn_weight=0.46, leg_cutoff=0.2, eye_height=0.82, max_health=16,
)

STRIDER = MobBlueprint(
    'strider', 'Strider', pieces(shapes.walker(1.64, 1.13, 0xAD5E4E, 0xDFAF62, 0xCA7E62, crest=True)), 1.0, 1.05,
    spawn_weight=0.42, leg_cutoff=1.0, eye_height=1.57, max_health=20,
)

BLAZE = MobBlueprint(
    'blaze', 'Blaze', pieces(shapes.firekin()), 1.0, 1.18,
    hostile=True, spawn_weight=0.34, leg_cutoff=0.2, eye_height=1.74, max_health=20,
)

IRON_GOLEM = MobBlueprint(
    'iron_golem', 'Iron Golem', pieces(shapes.walker(2.66, 1.49, 0x7E929C, 0xB18656, 0xA3B4AC, crest=True)), 1.05, 0.86,
    village_bound=True, spawn_weight=0.14, leg_cutoff=0.98, eye_height=2.48, max_health=60,
)

PIGLIN_BRUTE = replace(
    PIGLIN, parts=pieces(shapes.walker(1.76, 1.05, 0x704C56, 0xCF9958, 0xB6816A, crest=True)),
    key='piglin_brute', display_name='Piglin Brute', hostile=True, max_health=50, speed=1.52, spawn_weight=0.0,
)

WITHER_SKELETON = replace(
    SKELETON, parts=pieces(shapes.walker(1.89, .81, 0x394251, 0x776582, 0x616578, crest=True)),
    key='wither_skeleton', display_name='Wither Skeleton', max_health=20, speed=1.55, eye_height=2.1, burns_in_daylight=False, spawn_weight=0.0, scale=1.2,
)

WITHER = MobBlueprint(
    'wither', 'Wither', pieces(shapes.triad()), 1.0, 1.75,
    hostile=True, max_health=300, eye_height=3.0, spawn_weight=0.0, leg_cutoff=0.0,
)

SPIDER = MobBlueprint(
    'spider', 'Spider', pieces(shapes.beetle()), 1.0, 2.25,
    hostile=True, spawn_weight=0.52, leg_cutoff=0.38, eye_height=0.65, max_health=16, cave_spawn=True,
)

SHULKER = MobBlueprint(
    'shulker', 'Shulker', pieces(shapes.shell()), 1.0, 0.0,
    hostile=True, max_health=30, eye_height=0.65, spawn_weight=0.0, leg_cutoff=0.0,
)

ENDER_DRAGON = MobBlueprint(
    'ender_dragon', 'Ender Dragon', pieces(shapes.drake()), 1.0, 14.0,
    hostile=True, max_health=200, eye_height=3.0, spawn_weight=0.0, leg_cutoff=0.0,
)

SILVERFISH = MobBlueprint(
    'silverfish', 'Silverfish', pieces(shapes.crawler()), 1.0, 2.5,
    hostile=True, max_health=8, eye_height=0.13, spawn_weight=0.0, leg_cutoff=0.0,
)

BLUEPRINTS: Final[tuple[MobBlueprint, ...]] = (
    COW, PIG, SHEEP, CHICKEN, WOLF, CAT, VILLAGER, ZOMBIE, SKELETON, CREEPER,
    ENDERMAN, PIGLIN, ZOMBIFIED_PIGLIN, HOGLIN, ZOGLIN, MAGMA_CUBE, STRIDER,
    BLAZE, IRON_GOLEM, PIGLIN_BRUTE, WITHER_SKELETON, WITHER, SPIDER, SHULKER, ENDER_DRAGON,
    SILVERFISH,
)
BLUEPRINT_BY_KEY: Final[dict[str, MobBlueprint]] = {blueprint.key: blueprint for blueprint in BLUEPRINTS}
