"""Compact block registry and atlas-tile selection.

The world still stores one byte per block ID and one byte per yaw rotation.
Face materials use an unsigned-short lookup texture, so the 16x16 atlas can
use every tile index while keeping the established indices 0..62 stable.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

# ---------------------------------------------------------------------------
# Stable block IDs.  IDs 0..12 are kept compatible with the earlier save format.
# ---------------------------------------------------------------------------
AIR: Final[int] = 0
GRASS: Final[int] = 1
DIRT: Final[int] = 2
STONE: Final[int] = 3
COBBLESTONE: Final[int] = 4
SAND: Final[int] = 5
PLANKS: Final[int] = 6
LEAVES: Final[int] = 7
WATER: Final[int] = 8
LOG: Final[int] = 9
BRICK: Final[int] = 10
WOOL: Final[int] = 11
BEDROCK: Final[int] = 12

GLASS: Final[int] = 13
STONE_BRICKS: Final[int] = 14
MOSSY_COBBLE: Final[int] = 15
SPRUCE_PLANKS: Final[int] = 16
SPRUCE_LOG: Final[int] = 17
SPRUCE_LEAVES: Final[int] = 18
PATH: Final[int] = 19
FARMLAND: Final[int] = 20
HAY_BALE: Final[int] = 21
BOOKSHELF: Final[int] = 22
CRAFTING_TABLE: Final[int] = 23
FURNACE: Final[int] = 24
COAL_ORE: Final[int] = 25
IRON_ORE: Final[int] = 26
GOLD_ORE: Final[int] = 27
DIAMOND_ORE: Final[int] = 28
SNOW: Final[int] = 29
SANDSTONE: Final[int] = 30
SANDSTONE_BRICKS: Final[int] = 31
CLAY: Final[int] = 32
CACTUS: Final[int] = 33
PUMPKIN: Final[int] = 34
JACK_O_LANTERN: Final[int] = 35
IRON_BLOCK: Final[int] = 36
GOLD_BLOCK: Final[int] = 37
DIAMOND_BLOCK: Final[int] = 38
GLOWSTONE: Final[int] = 39
OBSIDIAN: Final[int] = 40
GRAVEL: Final[int] = 41
RED_WOOL: Final[int] = 42
BLUE_WOOL: Final[int] = 43
GREEN_WOOL: Final[int] = 44
BLACK_WOOL: Final[int] = 45
MOSSY_STONE_BRICKS: Final[int] = 46
CRACKED_STONE_BRICKS: Final[int] = 47
DARK_PLANKS: Final[int] = 48
DARK_LOG: Final[int] = 49
DARK_LEAVES: Final[int] = 50
PACKED_MUD: Final[int] = 51
TERRACOTTA: Final[int] = 52
EMERALD_BLOCK: Final[int] = 53
LAMP_BLOCK: Final[int] = 54
NETHERRACK: Final[int] = 55
SOUL_SAND: Final[int] = 56
NETHER_BRICKS: Final[int] = 57
LAVA: Final[int] = 58
NETHER_PORTAL: Final[int] = 59
CHEST: Final[int] = 60
BED: Final[int] = 61

# Internal village-model blocks.  They intentionally stay out of the creative
# inventory: terrain generation uses them to preserve the sub-voxel silhouettes
# of the official Java village structures without changing the one-byte world
# storage format or consuming additional atlas tiles.
OAK_STAIRS: Final[int] = 62
OAK_STAIRS_TOP: Final[int] = 63
OAK_STAIRS_OUTER_LEFT: Final[int] = 64
OAK_STAIRS_OUTER_RIGHT: Final[int] = 65
COBBLESTONE_STAIRS: Final[int] = 66
COBBLESTONE_STAIRS_TOP: Final[int] = 67
SMOOTH_STONE_SLAB: Final[int] = 68
COBBLESTONE_SLAB: Final[int] = 69
GLASS_PANE: Final[int] = 70
OAK_DOOR: Final[int] = 71
OAK_FENCE_POST: Final[int] = 72
OAK_FENCE_END: Final[int] = 73
OAK_FENCE_STRAIGHT: Final[int] = 74
OAK_LOG_HORIZONTAL: Final[int] = 75
COBBLESTONE_WALL: Final[int] = 76
COBBLESTONE_WALL_END: Final[int] = 77
VILLAGE_TORCH: Final[int] = 78
VILLAGE_PRESSURE_PLATE: Final[int] = 79
VILLAGE_LADDER: Final[int] = 80
VILLAGE_IRON_BARS: Final[int] = 81
VILLAGE_GRINDSTONE: Final[int] = 82
VILLAGE_LECTERN: Final[int] = 83
VILLAGE_BREWING_STAND: Final[int] = 84
VILLAGE_WHITE_BED: Final[int] = 85
VILLAGE_YELLOW_BED: Final[int] = 86
VILLAGE_WALL_TORCH: Final[int] = 87

# Survival/object states appended after the original registry.  Never recycle
# these IDs: edits and survival saves store the raw one-byte value.
TNT: Final[int] = 88
OAK_DOOR_TOP: Final[int] = 89
OAK_DOOR_OPEN: Final[int] = 90
OAK_DOOR_TOP_OPEN: Final[int] = 91
BED_HEAD: Final[int] = 92
VILLAGE_WHITE_BED_HEAD: Final[int] = 93
VILLAGE_YELLOW_BED_HEAD: Final[int] = 94

# Nether terrain and structure blocks.  These IDs are append-only so worlds
# written by every earlier build keep their exact byte-level meaning.
BASALT: Final[int] = 95
BLACKSTONE: Final[int] = 96
POLISHED_BLACKSTONE_BRICKS: Final[int] = 97
GILDED_BLACKSTONE: Final[int] = 98
WARPED_NYLIUM: Final[int] = 99
WARPED_STEM: Final[int] = 100
WARPED_WART_BLOCK: Final[int] = 101
SHROOMLIGHT: Final[int] = 102
CRIMSON_NYLIUM: Final[int] = 103
CRIMSON_STEM: Final[int] = 104
NETHER_WART_BLOCK: Final[int] = 105
MAGMA_BLOCK: Final[int] = 106
SOUL_SOIL: Final[int] = 107
SPAWNER: Final[int] = 108
WITHER_SKELETON_SKULL: Final[int] = 109
NETHER_GOLD_ORE: Final[int] = 110
WARPED_PLANKS: Final[int] = 111
CRIMSON_PLANKS: Final[int] = 112
POPPY: Final[int] = 113
FIRE: Final[int] = 114
QUARTZ_BLOCK: Final[int] = 115
RAIL: Final[int] = 116
COBWEB: Final[int] = 117
END_STONE: Final[int] = 118
END_STONE_BRICKS: Final[int] = 119
PURPUR_BLOCK: Final[int] = 120
PURPUR_PILLAR: Final[int] = 121
PURPUR_STAIRS: Final[int] = 122
PURPUR_SLAB: Final[int] = 123
END_ROD: Final[int] = 124
CHORUS_PLANT: Final[int] = 125
CHORUS_FLOWER: Final[int] = 126
END_PORTAL_FRAME: Final[int] = 127
END_PORTAL_FRAME_EYE: Final[int] = 128
END_PORTAL: Final[int] = 129
END_GATEWAY: Final[int] = 130
SHULKER_BOX: Final[int] = 131
ITEM_FRAME: Final[int] = 132
ITEM_FRAME_ELYTRA: Final[int] = 133
DRAGON_EGG: Final[int] = 134
END_CRYSTAL: Final[int] = 135
EMERALD_ORE: Final[int] = 136
MAGENTA_STAINED_GLASS: Final[int] = 137
PURPUR_STAIRS_TOP: Final[int] = 138
PURPUR_STAIRS_OUTER_LEFT: Final[int] = 139
PURPUR_STAIRS_OUTER_RIGHT: Final[int] = 140
PURPUR_STAIRS_INNER_LEFT: Final[int] = 141
PURPUR_STAIRS_INNER_RIGHT: Final[int] = 142
PURPUR_STAIRS_TOP_OUTER_LEFT: Final[int] = 143
PURPUR_STAIRS_TOP_OUTER_RIGHT: Final[int] = 144
PURPUR_STAIRS_TOP_INNER_LEFT: Final[int] = 145
PURPUR_STAIRS_TOP_INNER_RIGHT: Final[int] = 146
PURPUR_SLAB_TOP: Final[int] = 147
PURPUR_PILLAR_HORIZONTAL: Final[int] = 148
END_ROD_HORIZONTAL: Final[int] = 149
MAGENTA_WALL_BANNER: Final[int] = 150
DRAGON_WALL_HEAD: Final[int] = 151

DOOR_BLOCK_IDS: Final[frozenset[int]] = frozenset(
    (OAK_DOOR, OAK_DOOR_TOP, OAK_DOOR_OPEN, OAK_DOOR_TOP_OPEN)
)
CLOSED_DOOR_BLOCK_IDS: Final[frozenset[int]] = frozenset(
    (OAK_DOOR, OAK_DOOR_TOP)
)
OPEN_DOOR_BLOCK_IDS: Final[frozenset[int]] = frozenset(
    (OAK_DOOR_OPEN, OAK_DOOR_TOP_OPEN)
)
BED_BLOCK_IDS: Final[frozenset[int]] = frozenset(
    (
        BED,
        BED_HEAD,
        VILLAGE_WHITE_BED,
        VILLAGE_WHITE_BED_HEAD,
        VILLAGE_YELLOW_BED,
        VILLAGE_YELLOW_BED_HEAD,
    )
)
BED_FOOT_BLOCK_IDS: Final[frozenset[int]] = frozenset(
    (BED, VILLAGE_WHITE_BED, VILLAGE_YELLOW_BED)
)
BED_HEAD_BLOCK_IDS: Final[frozenset[int]] = frozenset(
    (BED_HEAD, VILLAGE_WHITE_BED_HEAD, VILLAGE_YELLOW_BED_HEAD)
)

# Used only by the mesher if a required neighbor is unexpectedly absent.
MISSING_BLOCK: Final[int] = 255

FACE_NEG_X: Final[int] = 0
FACE_POS_X: Final[int] = 1
FACE_NEG_Y: Final[int] = 2
FACE_POS_Y: Final[int] = 3
FACE_NEG_Z: Final[int] = 4
FACE_POS_Z: Final[int] = 5
FACE_COUNT: Final[int] = 6

RENDER_NONE: Final[int] = 0
RENDER_OPAQUE: Final[int] = 1
RENDER_WATER: Final[int] = 2
RENDER_GLASS: Final[int] = 3

# ---------------------------------------------------------------------------
# 16x16 atlas.  Indices 0..62 are the exact legacy ordering.
# ---------------------------------------------------------------------------
TILE_BEDROCK = 0
TILE_BRICK = 1
TILE_COBBLESTONE = 2
TILE_DIRT = 3
TILE_GRASS_SIDE = 4
TILE_GRASS_TOP = 5
TILE_LEAVES = 6
TILE_LOG_SIDE = 7
TILE_LOG_TOP = 8
TILE_PLANKS = 9
TILE_SAND = 10
TILE_STONE = 11
TILE_WATER = 12
TILE_WOOL = 13
TILE_GLASS = 14
TILE_STONE_BRICKS = 15
TILE_MOSSY_COBBLE = 16
TILE_SPRUCE_PLANKS = 17
TILE_SPRUCE_LOG_SIDE = 18
TILE_CHEST_TOP = 19
TILE_SPRUCE_LOG_TOP = TILE_LOG_TOP
TILE_SPRUCE_LEAVES = 20
TILE_PATH = 21
TILE_FARMLAND = 22
TILE_HAY_SIDE = 23
TILE_NETHERRACK = 24
TILE_HAY_TOP = TILE_HAY_SIDE
TILE_BOOKSHELF = 25
TILE_CRAFTING_SIDE = 26
TILE_CRAFTING_TOP = 27
TILE_SOUL_SAND = 28
TILE_FURNACE_SIDE = TILE_STONE
TILE_FURNACE_FRONT = 29
TILE_COAL_ORE = 30
TILE_IRON_ORE = 31
TILE_GOLD_ORE = 32
TILE_DIAMOND_ORE = 33
TILE_SNOW = 34
TILE_SANDSTONE = 35
TILE_SANDSTONE_BRICKS = 36
TILE_CLAY = 37
TILE_CACTUS_SIDE = 38
TILE_NETHER_BRICKS = 39
TILE_CACTUS_TOP = TILE_CACTUS_SIDE
TILE_PUMPKIN_SIDE = 40
TILE_LAVA = 41
TILE_PUMPKIN_TOP = TILE_PUMPKIN_SIDE
TILE_JACK_O_LANTERN = 42
TILE_IRON_BLOCK = 43
TILE_GOLD_BLOCK = 44
TILE_DIAMOND_BLOCK = 45
TILE_GLOWSTONE = 46
TILE_OBSIDIAN = 47
TILE_GRAVEL = 48
TILE_RED_WOOL = 49
TILE_BLUE_WOOL = 50
TILE_GREEN_WOOL = 51
TILE_BLACK_WOOL = 52
TILE_NETHER_PORTAL = 53
TILE_CHEST_SIDE = 54
TILE_MOSSY_STONE_BRICKS = TILE_STONE_BRICKS
TILE_CRACKED_STONE_BRICKS = TILE_STONE_BRICKS
TILE_DARK_PLANKS = 55
TILE_DARK_LOG_SIDE = 56
TILE_CHEST_FRONT = 57
TILE_DARK_LOG_TOP = TILE_LOG_TOP
TILE_DARK_LEAVES = 58
TILE_PACKED_MUD = 59
TILE_TERRACOTTA = 60
TILE_EMERALD_BLOCK = 61
TILE_LAMP = 62

# Additional object and face variants.  Existing tile indices never move.
TILE_TNT_SIDE = 63
TILE_TNT_TOP = 64
TILE_TNT_BOTTOM = 65
TILE_OAK_DOOR_BOTTOM = 66
TILE_OAK_DOOR_TOP = 67
TILE_IRON_BARS = 68
TILE_TORCH = 69
TILE_LANTERN = 70
TILE_BED_DOWN = 71
TILE_RED_BED_FOOT_UP = 72
TILE_RED_BED_HEAD_UP = 73
TILE_RED_BED_FOOT_EAST = 74
TILE_RED_BED_FOOT_WEST = 75
TILE_RED_BED_FOOT_SOUTH = 76
TILE_BED_HEAD_NORTH = 77
TILE_RED_BED_HEAD_EAST = 78
TILE_RED_BED_HEAD_WEST = 79
TILE_WHITE_BED_FOOT_UP = 80
TILE_WHITE_BED_HEAD_UP = 81
TILE_WHITE_BED_FOOT_EAST = 82
TILE_WHITE_BED_FOOT_WEST = 83
TILE_WHITE_BED_FOOT_SOUTH = 84
TILE_WHITE_BED_HEAD_EAST = 85
TILE_WHITE_BED_HEAD_WEST = 86
TILE_YELLOW_BED_FOOT_UP = 87
TILE_YELLOW_BED_HEAD_UP = 88
TILE_YELLOW_BED_FOOT_EAST = 89
TILE_YELLOW_BED_FOOT_WEST = 90
TILE_YELLOW_BED_FOOT_SOUTH = 91
TILE_YELLOW_BED_HEAD_EAST = 92
TILE_YELLOW_BED_HEAD_WEST = 93
TILE_FURNACE_SIDE = 94
TILE_FURNACE_TOP = 95
TILE_HAY_TOP = 96
TILE_CACTUS_TOP = 97
TILE_CACTUS_BOTTOM = 98
TILE_PUMPKIN_TOP = 99
TILE_MOSSY_STONE_BRICKS = 100
TILE_CRACKED_STONE_BRICKS = 101
TILE_LADDER = 102
TILE_GRINDSTONE_SIDE = 103
TILE_GRINDSTONE_ROUND = 104
TILE_GRINDSTONE_PIVOT = 105
TILE_LECTERN_BASE = 106
TILE_LECTERN_FRONT = 107
TILE_LECTERN_SIDES = 108
TILE_LECTERN_TOP = 109
TILE_BREWING_STAND = 110
TILE_BREWING_STAND_BASE = 111
TILE_SMOOTH_STONE = 112
TILE_SPRUCE_LOG_TOP = 113
TILE_DARK_LOG_TOP = 114
TILE_GLASS_PANE_TOP = 115

# Appended Nether biome/structure materials.  As with block IDs, atlas slots
# are never inserted into the established range because face maps persist in
# already-uploaded chunks during a live rebuild.
TILE_BASALT_SIDE = 116
TILE_BASALT_TOP = 117
TILE_BLACKSTONE_SIDE = 118
TILE_BLACKSTONE_TOP = 119
TILE_POLISHED_BLACKSTONE_BRICKS = 120
TILE_GILDED_BLACKSTONE = 121
TILE_WARPED_NYLIUM_SIDE = 122
TILE_WARPED_NYLIUM_TOP = 123
TILE_WARPED_STEM_SIDE = 124
TILE_WARPED_STEM_TOP = 125
TILE_WARPED_WART_BLOCK = 126
TILE_SHROOMLIGHT = 127
TILE_CRIMSON_NYLIUM_SIDE = 128
TILE_CRIMSON_NYLIUM_TOP = 129
TILE_CRIMSON_STEM_SIDE = 130
TILE_CRIMSON_STEM_TOP = 131
TILE_NETHER_WART_BLOCK = 132
TILE_MAGMA = 133
TILE_SOUL_SOIL = 134
TILE_SPAWNER = 135
TILE_WITHER_SKELETON_SKULL_SIDE = 136
TILE_WITHER_SKELETON_SKULL_FRONT = 137
TILE_WITHER_SKELETON_SKULL_TOP = 138
TILE_WITHER_SKELETON_SKULL_BACK = 139

from bed_model import BED_LEG_TILE_NAMES
from end_city_decor_models import END_CITY_DECOR_TILE_NAMES

TILE_NAMES: Final[tuple[str, ...]] = (
    "bedrock", "brick", "cobblestone", "dirt",
    "grass_side", "grass_top", "leaves", "log_side",
    "log_top", "planks", "sand", "stone",
    "water", "wool", "glass", "stone_bricks",
    "mossy_cobble", "spruce_planks", "spruce_log_side", "chest_top",
    "spruce_leaves", "path", "farmland", "hay_side",
    "netherrack", "bookshelf", "crafting_side", "crafting_top",
    "soul_sand", "furnace_front", "coal_ore", "iron_ore",
    "gold_ore", "diamond_ore", "snow", "sandstone",
    "sandstone_bricks", "clay", "cactus_side", "nether_bricks",
    "pumpkin_side", "lava", "jack_o_lantern", "iron_block",
    "gold_block", "diamond_block", "glowstone", "obsidian",
    "gravel", "red_wool", "blue_wool", "green_wool",
    "black_wool", "nether_portal", "chest_side", "dark_planks",
    "dark_log_side", "chest_front", "dark_leaves", "packed_mud",
    "terracotta", "emerald_block", "lamp",
    "tnt_side", "tnt_top", "tnt_bottom", "oak_door_bottom",
    "oak_door_top", "iron_bars", "torch", "lantern",
    "bed_down", "red_bed_foot_up", "red_bed_head_up",
    "red_bed_foot_east", "red_bed_foot_west", "red_bed_foot_south",
    "bed_head_north", "red_bed_head_east", "red_bed_head_west",
    "white_bed_foot_up", "white_bed_head_up", "white_bed_foot_east",
    "white_bed_foot_west", "white_bed_foot_south",
    "white_bed_head_east", "white_bed_head_west",
    "yellow_bed_foot_up", "yellow_bed_head_up",
    "yellow_bed_foot_east", "yellow_bed_foot_west",
    "yellow_bed_foot_south", "yellow_bed_head_east",
    "yellow_bed_head_west", "furnace_side", "furnace_top", "hay_top",
    "cactus_top", "cactus_bottom", "pumpkin_top", "mossy_stone_bricks",
    "cracked_stone_bricks", "ladder", "grindstone_side",
    "grindstone_round", "grindstone_pivot", "lectern_base",
    "lectern_front", "lectern_sides", "lectern_top", "brewing_stand",
    "brewing_stand_base", "smooth_stone", "spruce_log_top",
    "dark_log_top", "glass_pane_top",
    "basalt_side", "basalt_top", "blackstone_side", "blackstone_top",
    "polished_blackstone_bricks", "gilded_blackstone",
    "warped_nylium_side", "warped_nylium_top",
    "warped_stem_side", "warped_stem_top", "warped_wart_block",
    "shroomlight", "crimson_nylium_side", "crimson_nylium_top",
    "crimson_stem_side", "crimson_stem_top", "nether_wart_block",
    "magma", "soul_soil", "spawner", "wither_skeleton_skull_side",
    "wither_skeleton_skull_front", "wither_skeleton_skull_top",
    "wither_skeleton_skull_back",
) + BED_LEG_TILE_NAMES + (
    "nether_gold_ore", "warped_planks", "crimson_planks", "poppy",
    "quartz_block_side", "quartz_block_top",
    "rail", "cobweb",
    "end_stone", "end_stone_bricks", "purpur_block", "purpur_pillar_side",
    "purpur_pillar_top", "end_rod", "chorus_plant", "chorus_flower",
    "end_portal_frame_side", "end_portal_frame_top", "end_portal_frame_eye",
    "dragon_egg", "birch_planks", "item_frame",
    "shulker_box_side", "shulker_box_top", "shulker_box_bottom",
    "shulker_box_north", "shulker_box_east", "shulker_box_south",
    "emerald_ore",
    "magenta_stained_glass",
) + END_CITY_DECOR_TILE_NAMES
# Derive named slots without tying older blocks to the last appended tile.
TILE_MAGENTA_STAINED_GLASS: Final[int] = TILE_NAMES.index("magenta_stained_glass")
TILE_END_CITY_DECOR: Final[int] = TILE_NAMES.index(END_CITY_DECOR_TILE_NAMES[0])
TILE_EMERALD_ORE: Final[int] = TILE_NAMES.index("emerald_ore")
TILE_NETHER_GOLD_ORE: Final[int] = TILE_NAMES.index("nether_gold_ore")
TILE_WARPED_PLANKS: Final[int] = TILE_NAMES.index("warped_planks")
TILE_CRIMSON_PLANKS: Final[int] = TILE_NAMES.index("crimson_planks")
TILE_POPPY: Final[int] = TILE_NAMES.index("poppy")
TILE_QUARTZ_BLOCK_SIDE: Final[int] = TILE_NAMES.index("quartz_block_side")
TILE_QUARTZ_BLOCK_TOP: Final[int] = TILE_NAMES.index("quartz_block_top")
TILE_RAIL: Final[int] = TILE_NAMES.index("rail")
TILE_COBWEB: Final[int] = TILE_NAMES.index("cobweb")
TILE_END_STONE: Final[int] = TILE_NAMES.index("end_stone")
TILE_END_STONE_BRICKS: Final[int] = TILE_NAMES.index("end_stone_bricks")
TILE_PURPUR_BLOCK: Final[int] = TILE_NAMES.index("purpur_block")
TILE_PURPUR_PILLAR_SIDE: Final[int] = TILE_NAMES.index("purpur_pillar_side")
TILE_PURPUR_PILLAR_TOP: Final[int] = TILE_NAMES.index("purpur_pillar_top")
TILE_END_ROD: Final[int] = TILE_NAMES.index("end_rod")
TILE_CHORUS_PLANT: Final[int] = TILE_NAMES.index("chorus_plant")
TILE_CHORUS_FLOWER: Final[int] = TILE_NAMES.index("chorus_flower")
TILE_END_PORTAL_FRAME_SIDE: Final[int] = TILE_NAMES.index("end_portal_frame_side")
TILE_END_PORTAL_FRAME_TOP: Final[int] = TILE_NAMES.index("end_portal_frame_top")
TILE_END_PORTAL_FRAME_EYE: Final[int] = TILE_NAMES.index("end_portal_frame_eye")
TILE_DRAGON_EGG: Final[int] = TILE_NAMES.index("dragon_egg")
TILE_BIRCH_PLANKS: Final[int] = TILE_NAMES.index("birch_planks")
TILE_ITEM_FRAME: Final[int] = TILE_NAMES.index("item_frame")
TILE_SHULKER_BOX_SIDE: Final[int] = TILE_NAMES.index("shulker_box_side")
TILE_SHULKER_BOX_TOP: Final[int] = TILE_NAMES.index("shulker_box_top")
TILE_SHULKER_BOX_BOTTOM: Final[int] = TILE_NAMES.index("shulker_box_bottom")
TILE_SHULKER_BOX_NORTH: Final[int] = TILE_NAMES.index("shulker_box_north")
TILE_SHULKER_BOX_EAST: Final[int] = TILE_NAMES.index("shulker_box_east")
TILE_SHULKER_BOX_SOUTH: Final[int] = TILE_NAMES.index("shulker_box_south")
MAX_ATLAS_TILE_INDEX: Final[int] = len(TILE_NAMES) - 1


@dataclass(frozen=True, slots=True)
class BlockType:
    block_id: int
    name: str
    solid: bool
    occludes: bool
    render_group: int
    tiles: tuple[int, int, int, int, int, int]
    shape: str = "cube"
    removable: bool = True
    yaw_rotatable: bool = True
    category: str = "Building"

    @property
    def renderable(self) -> bool:
        return self.render_group != RENDER_NONE

    @property
    def full_face_occluder(self) -> bool:
        """Whether this block completely covers a neighboring voxel face.

        ``occludes`` is registry data, while this derived value also guards
        against treating a fractional/custom model as a full voxel cube.  A
        pane, ladder, door or workstation may contain opaque texels, but the
        uncovered parts of the neighboring cube still have to be rendered so
        they remain visible through the model's transparent pixels and gaps.
        """

        return self.occludes and self.shape == "cube"


def _all_faces(tile: int) -> tuple[int, int, int, int, int, int]:
    return (tile,) * FACE_COUNT


def _cube(
    block_id: int,
    name: str,
    tile: int,
    *,
    category: str = "Building",
    occludes: bool = True,
    removable: bool = True,
    yaw_rotatable: bool = True,
) -> BlockType:
    return BlockType(
        block_id,
        name,
        solid=True,
        occludes=occludes,
        render_group=RENDER_OPAQUE,
        tiles=_all_faces(tile),
        removable=removable,
        yaw_rotatable=yaw_rotatable,
        category=category,
    )


def _village_shape(
    block_id: int,
    name: str,
    tile: int,
    shape: str,
    *,
    solid: bool = True,
) -> BlockType:
    return BlockType(
        block_id,
        name,
        solid=solid,
        occludes=False,
        render_group=RENDER_OPAQUE,
        tiles=_all_faces(tile),
        shape=shape,
        category="Village",
    )


def _door_piece(block_id: int, name: str, tile: int, *, open_state: bool) -> BlockType:
    """Return one renderable door half with a distinct settled state model.

    The saved yaw always describes the closed facing.  ``door_open`` tells the
    mesher to swing the thin slab one quarter-turn around the left hinge while
    retaining that saved facing.  Keeping this distinction in the registry is
    important for doors restored from disk, which have no transient animation
    entity to communicate their open pose.
    """

    return BlockType(
        block_id,
        name,
        solid=not open_state,
        occludes=False,
        render_group=RENDER_OPAQUE,
        tiles=_all_faces(tile),
        shape="door_open" if open_state else "door",
        category="Building",
    )


def _bed_piece(
    block_id: int,
    name: str,
    *,
    bottom: int,
    top: int,
    east: int,
    west: int,
    end: int,
) -> BlockType:
    """Return one low, yaw-rotatable cot half."""

    return BlockType(
        block_id,
        name,
        solid=True,
        occludes=False,
        render_group=RENDER_OPAQUE,
        tiles=(east, west, bottom, top, end, end),
        shape="bed",
        category="Village",
    )


BLOCK_TYPES: Final[dict[int, BlockType]] = {
    AIR: BlockType(AIR, "Air", False, False, RENDER_NONE, _all_faces(TILE_DIRT), yaw_rotatable=False, category="Hidden"),
    GRASS: BlockType(
        GRASS, "Grass Block", True, True, RENDER_OPAQUE,
        (TILE_GRASS_SIDE, TILE_GRASS_SIDE, TILE_DIRT, TILE_GRASS_TOP, TILE_GRASS_SIDE, TILE_GRASS_SIDE),
        category="Natural",
    ),
    DIRT: _cube(DIRT, "Dirt", TILE_DIRT, category="Natural"),
    STONE: _cube(STONE, "Stone", TILE_STONE, category="Natural"),
    COBBLESTONE: _cube(COBBLESTONE, "Cobblestone", TILE_COBBLESTONE),
    SAND: _cube(SAND, "Sand", TILE_SAND, category="Natural"),
    PLANKS: _cube(PLANKS, "Oak Planks", TILE_PLANKS),
    LEAVES: _cube(LEAVES, "Oak Leaves", TILE_LEAVES, category="Natural"),
    WATER: BlockType(WATER, "Water", False, False, RENDER_WATER, _all_faces(TILE_WATER), yaw_rotatable=False, category="Natural"),
    LOG: BlockType(LOG, "Oak Log", True, True, RENDER_OPAQUE,
        (TILE_LOG_SIDE, TILE_LOG_SIDE, TILE_LOG_TOP, TILE_LOG_TOP, TILE_LOG_SIDE, TILE_LOG_SIDE), category="Natural"),
    BRICK: _cube(BRICK, "Bricks", TILE_BRICK),
    WOOL: _cube(WOOL, "White Wool", TILE_WOOL, category="Colour"),
    BEDROCK: _cube(BEDROCK, "Bedrock", TILE_BEDROCK, category="Natural", removable=False, yaw_rotatable=False),
    GLASS: _cube(GLASS, "Glass", TILE_GLASS, occludes=False),
    STONE_BRICKS: _cube(STONE_BRICKS, "Stone Bricks", TILE_STONE_BRICKS),
    MOSSY_COBBLE: _cube(MOSSY_COBBLE, "Mossy Cobblestone", TILE_MOSSY_COBBLE),
    SPRUCE_PLANKS: _cube(SPRUCE_PLANKS, "Spruce Planks", TILE_SPRUCE_PLANKS),
    SPRUCE_LOG: BlockType(SPRUCE_LOG, "Spruce Log", True, True, RENDER_OPAQUE,
        (TILE_SPRUCE_LOG_SIDE, TILE_SPRUCE_LOG_SIDE, TILE_SPRUCE_LOG_TOP, TILE_SPRUCE_LOG_TOP, TILE_SPRUCE_LOG_SIDE, TILE_SPRUCE_LOG_SIDE), category="Natural"),
    SPRUCE_LEAVES: _cube(SPRUCE_LEAVES, "Spruce Leaves", TILE_SPRUCE_LEAVES, category="Natural"),
    PATH: BlockType(PATH, "Village Path", True, True, RENDER_OPAQUE,
        (TILE_DIRT, TILE_DIRT, TILE_DIRT, TILE_PATH, TILE_DIRT, TILE_DIRT), yaw_rotatable=False, category="Natural"),
    FARMLAND: BlockType(FARMLAND, "Farmland", True, True, RENDER_OPAQUE,
        (TILE_DIRT, TILE_DIRT, TILE_DIRT, TILE_FARMLAND, TILE_DIRT, TILE_DIRT), yaw_rotatable=False, category="Village"),
    HAY_BALE: BlockType(HAY_BALE, "Hay Bale", True, True, RENDER_OPAQUE,
        (TILE_HAY_SIDE, TILE_HAY_SIDE, TILE_HAY_TOP, TILE_HAY_TOP, TILE_HAY_SIDE, TILE_HAY_SIDE), category="Village"),
    BOOKSHELF: _cube(BOOKSHELF, "Bookshelf", TILE_BOOKSHELF, category="Village"),
    CRAFTING_TABLE: BlockType(CRAFTING_TABLE, "Crafting Table", True, True, RENDER_OPAQUE,
        (TILE_CRAFTING_SIDE, TILE_CRAFTING_SIDE, TILE_PLANKS, TILE_CRAFTING_TOP, TILE_CRAFTING_SIDE, TILE_CRAFTING_SIDE), category="Village"),
    FURNACE: BlockType(FURNACE, "Furnace", True, True, RENDER_OPAQUE,
        (TILE_FURNACE_SIDE, TILE_FURNACE_SIDE, TILE_FURNACE_TOP, TILE_FURNACE_TOP, TILE_FURNACE_SIDE, TILE_FURNACE_FRONT), category="Village"),
    COAL_ORE: _cube(COAL_ORE, "Coal Ore", TILE_COAL_ORE, category="Ores"),
    IRON_ORE: _cube(IRON_ORE, "Iron Ore", TILE_IRON_ORE, category="Ores"),
    GOLD_ORE: _cube(GOLD_ORE, "Gold Ore", TILE_GOLD_ORE, category="Ores"),
    NETHER_GOLD_ORE: _cube(
        NETHER_GOLD_ORE, "Nether Gold Ore", TILE_NETHER_GOLD_ORE, category="Ores",
    ),
    DIAMOND_ORE: _cube(DIAMOND_ORE, "Diamond Ore", TILE_DIAMOND_ORE, category="Ores"),
    SNOW: _cube(SNOW, "Snow Block", TILE_SNOW, category="Natural"),
    SANDSTONE: _cube(SANDSTONE, "Sandstone", TILE_SANDSTONE),
    SANDSTONE_BRICKS: _cube(SANDSTONE_BRICKS, "Cut Sandstone", TILE_SANDSTONE_BRICKS),
    CLAY: _cube(CLAY, "Clay", TILE_CLAY, category="Natural"),
    # The narrow cactus stem leaves the neighboring block faces visible.
    CACTUS: BlockType(CACTUS, "Cactus", True, False, RENDER_OPAQUE,
        (TILE_CACTUS_SIDE, TILE_CACTUS_SIDE, TILE_CACTUS_BOTTOM, TILE_CACTUS_TOP, TILE_CACTUS_SIDE, TILE_CACTUS_SIDE), shape="cactus", category="Natural"),
    PUMPKIN: BlockType(PUMPKIN, "Pumpkin", True, True, RENDER_OPAQUE,
        (TILE_PUMPKIN_SIDE, TILE_PUMPKIN_SIDE, TILE_PUMPKIN_TOP, TILE_PUMPKIN_TOP, TILE_PUMPKIN_SIDE, TILE_PUMPKIN_SIDE), category="Village"),
    JACK_O_LANTERN: BlockType(JACK_O_LANTERN, "Jack o'Lantern", True, True, RENDER_OPAQUE,
        (TILE_PUMPKIN_SIDE, TILE_PUMPKIN_SIDE, TILE_PUMPKIN_TOP, TILE_PUMPKIN_TOP, TILE_PUMPKIN_SIDE, TILE_JACK_O_LANTERN), category="Light"),
    IRON_BLOCK: _cube(IRON_BLOCK, "Iron Block", TILE_IRON_BLOCK, category="Blocks"),
    GOLD_BLOCK: _cube(GOLD_BLOCK, "Gold Block", TILE_GOLD_BLOCK, category="Blocks"),
    DIAMOND_BLOCK: _cube(DIAMOND_BLOCK, "Diamond Block", TILE_DIAMOND_BLOCK, category="Blocks"),
    GLOWSTONE: _cube(GLOWSTONE, "Glowstone", TILE_GLOWSTONE, category="Light"),
    OBSIDIAN: _cube(OBSIDIAN, "Obsidian", TILE_OBSIDIAN, category="Blocks"),
    GRAVEL: _cube(GRAVEL, "Gravel", TILE_GRAVEL, category="Natural"),
    RED_WOOL: _cube(RED_WOOL, "Red Wool", TILE_RED_WOOL, category="Colour"),
    BLUE_WOOL: _cube(BLUE_WOOL, "Blue Wool", TILE_BLUE_WOOL, category="Colour"),
    GREEN_WOOL: _cube(GREEN_WOOL, "Green Wool", TILE_GREEN_WOOL, category="Colour"),
    BLACK_WOOL: _cube(BLACK_WOOL, "Black Wool", TILE_BLACK_WOOL, category="Colour"),
    MOSSY_STONE_BRICKS: _cube(MOSSY_STONE_BRICKS, "Mossy Stone Bricks", TILE_MOSSY_STONE_BRICKS),
    CRACKED_STONE_BRICKS: _cube(CRACKED_STONE_BRICKS, "Cracked Stone Bricks", TILE_CRACKED_STONE_BRICKS),
    DARK_PLANKS: _cube(DARK_PLANKS, "Dark Oak Planks", TILE_DARK_PLANKS),
    DARK_LOG: BlockType(DARK_LOG, "Dark Oak Log", True, True, RENDER_OPAQUE,
        (TILE_DARK_LOG_SIDE, TILE_DARK_LOG_SIDE, TILE_DARK_LOG_TOP, TILE_DARK_LOG_TOP, TILE_DARK_LOG_SIDE, TILE_DARK_LOG_SIDE), category="Natural"),
    DARK_LEAVES: _cube(DARK_LEAVES, "Dark Oak Leaves", TILE_DARK_LEAVES, category="Natural"),
    PACKED_MUD: _cube(PACKED_MUD, "Packed Mud", TILE_PACKED_MUD),
    TERRACOTTA: _cube(TERRACOTTA, "Terracotta", TILE_TERRACOTTA),
    EMERALD_BLOCK: _cube(EMERALD_BLOCK, "Emerald Block", TILE_EMERALD_BLOCK, category="Blocks"),
    EMERALD_ORE: _cube(EMERALD_ORE, "Emerald Ore", TILE_EMERALD_ORE, category="Ores"),
    LAMP_BLOCK: BlockType(
        LAMP_BLOCK,
        "Village Lantern",
        False,
        False,
        RENDER_OPAQUE,
        _all_faces(TILE_LANTERN),
        shape="lantern",
        category="Light",
    ),
    NETHERRACK: _cube(NETHERRACK, "Netherrack", TILE_NETHERRACK, category="Nether"),
    SOUL_SAND: _cube(SOUL_SAND, "Soul Sand", TILE_SOUL_SAND, category="Nether"),
    NETHER_BRICKS: _cube(NETHER_BRICKS, "Nether Bricks", TILE_NETHER_BRICKS, category="Nether"),
    LAVA: BlockType(
        LAVA, "Lava", False, False, RENDER_OPAQUE,
        _all_faces(TILE_LAVA), yaw_rotatable=False, category="Nether",
    ),
    NETHER_PORTAL: BlockType(
        NETHER_PORTAL, "Nether Portal", False, False, RENDER_WATER,
        _all_faces(TILE_NETHER_PORTAL), yaw_rotatable=False, category="Hidden",
    ),
    CHEST: BlockType(
        CHEST, "Chest", True, True, RENDER_OPAQUE,
        (
            TILE_CHEST_SIDE,
            TILE_CHEST_SIDE,
            TILE_CHEST_TOP,
            TILE_CHEST_TOP,
            TILE_CHEST_SIDE,
            TILE_CHEST_FRONT,
        ),
        category="Village",
    ),
    BED: _bed_piece(
        BED,
        "Red Bed (Foot)",
        bottom=TILE_BED_DOWN,
        top=TILE_RED_BED_FOOT_UP,
        east=TILE_RED_BED_FOOT_EAST,
        west=TILE_RED_BED_FOOT_WEST,
        end=TILE_RED_BED_FOOT_SOUTH,
    ),
    OAK_STAIRS: _village_shape(
        OAK_STAIRS, "Oak Stairs", TILE_PLANKS, "stairs_bottom",
    ),
    OAK_STAIRS_TOP: _village_shape(
        OAK_STAIRS_TOP, "Oak Stairs (Top)", TILE_PLANKS, "stairs_top",
    ),
    OAK_STAIRS_OUTER_LEFT: _village_shape(
        OAK_STAIRS_OUTER_LEFT,
        "Oak Stairs (Outer Left)",
        TILE_PLANKS,
        "stairs_outer_left",
    ),
    OAK_STAIRS_OUTER_RIGHT: _village_shape(
        OAK_STAIRS_OUTER_RIGHT,
        "Oak Stairs (Outer Right)",
        TILE_PLANKS,
        "stairs_outer_right",
    ),
    COBBLESTONE_STAIRS: _village_shape(
        COBBLESTONE_STAIRS,
        "Cobblestone Stairs",
        TILE_COBBLESTONE,
        "stairs_bottom",
    ),
    COBBLESTONE_STAIRS_TOP: _village_shape(
        COBBLESTONE_STAIRS_TOP,
        "Cobblestone Stairs (Top)",
        TILE_COBBLESTONE,
        "stairs_top",
    ),
    SMOOTH_STONE_SLAB: _village_shape(
        SMOOTH_STONE_SLAB, "Smooth Stone Slab", TILE_SMOOTH_STONE, "slab_bottom",
    ),
    COBBLESTONE_SLAB: _village_shape(
        COBBLESTONE_SLAB,
        "Cobblestone Slab",
        TILE_COBBLESTONE,
        "slab_bottom",
    ),
    GLASS_PANE: BlockType(
        GLASS_PANE,
        "Glass Pane",
        True,
        False,
        RENDER_OPAQUE,
        (
            TILE_GLASS_PANE_TOP,
            TILE_GLASS_PANE_TOP,
            TILE_GLASS_PANE_TOP,
            TILE_GLASS_PANE_TOP,
            TILE_GLASS,
            TILE_GLASS,
        ),
        shape="pane",
        category="Village",
    ),
    OAK_DOOR: _door_piece(
        OAK_DOOR, "Oak Door (Lower)", TILE_OAK_DOOR_BOTTOM, open_state=False,
    ),
    OAK_FENCE_POST: _village_shape(
        OAK_FENCE_POST, "Oak Fence Post", TILE_PLANKS, "fence_post",
    ),
    OAK_FENCE_END: _village_shape(
        OAK_FENCE_END, "Oak Fence End", TILE_PLANKS, "fence_end",
    ),
    OAK_FENCE_STRAIGHT: _village_shape(
        OAK_FENCE_STRAIGHT,
        "Oak Fence Straight",
        TILE_PLANKS,
        "fence_straight",
    ),
    OAK_LOG_HORIZONTAL: BlockType(
        OAK_LOG_HORIZONTAL,
        "Horizontal Oak Log",
        True,
        True,
        RENDER_OPAQUE,
        (
            TILE_LOG_SIDE,
            TILE_LOG_SIDE,
            TILE_LOG_SIDE,
            TILE_LOG_SIDE,
            TILE_LOG_TOP,
            TILE_LOG_TOP,
        ),
        category="Village",
    ),
    COBBLESTONE_WALL: _village_shape(
        COBBLESTONE_WALL,
        "Cobblestone Wall Post",
        TILE_COBBLESTONE,
        "wall_post",
    ),
    COBBLESTONE_WALL_END: _village_shape(
        COBBLESTONE_WALL_END,
        "Cobblestone Wall End",
        TILE_COBBLESTONE,
        "wall_end",
    ),
    VILLAGE_TORCH: BlockType(
        VILLAGE_TORCH, "Torch", False, False, RENDER_OPAQUE,
        _all_faces(TILE_TORCH), shape="torch", category="Light",
    ),
    VILLAGE_WALL_TORCH: BlockType(
        VILLAGE_WALL_TORCH, "Wall Torch", False, False, RENDER_OPAQUE,
        _all_faces(TILE_TORCH), shape="wall_torch", category="Light",
    ),
    VILLAGE_PRESSURE_PLATE: _village_shape(
        VILLAGE_PRESSURE_PLATE,
        "Oak Pressure Plate",
        TILE_PLANKS,
        "pressure_plate",
        solid=False,
    ),
    VILLAGE_LADDER: _village_shape(
        VILLAGE_LADDER, "Village Ladder", TILE_LADDER, "ladder", solid=False,
    ),
    VILLAGE_IRON_BARS: _village_shape(
        VILLAGE_IRON_BARS, "Iron Bars", TILE_IRON_BARS, "iron_bars",
    ),
    VILLAGE_GRINDSTONE: BlockType(
        VILLAGE_GRINDSTONE,
        "Grindstone",
        True,
        False,
        RENDER_OPAQUE,
        (
            TILE_GRINDSTONE_SIDE,
            TILE_GRINDSTONE_SIDE,
            TILE_GRINDSTONE_ROUND,
            TILE_GRINDSTONE_ROUND,
            TILE_GRINDSTONE_ROUND,
            TILE_GRINDSTONE_ROUND,
        ),
        shape="grindstone",
        category="Village",
    ),
    VILLAGE_LECTERN: BlockType(
        VILLAGE_LECTERN,
        "Lectern",
        True,
        False,
        RENDER_OPAQUE,
        (
            TILE_LECTERN_SIDES,
            TILE_LECTERN_SIDES,
            TILE_LECTERN_BASE,
            TILE_LECTERN_TOP,
            TILE_LECTERN_SIDES,
            TILE_LECTERN_FRONT,
        ),
        shape="lectern",
        category="Village",
    ),
    VILLAGE_BREWING_STAND: _village_shape(
        VILLAGE_BREWING_STAND,
        "Brewing Stand",
        TILE_BREWING_STAND,
        "brewing_stand",
        solid=False,
    ),
    VILLAGE_WHITE_BED: _bed_piece(
        VILLAGE_WHITE_BED,
        "White Bed (Foot)",
        bottom=TILE_BED_DOWN,
        top=TILE_WHITE_BED_FOOT_UP,
        east=TILE_WHITE_BED_FOOT_EAST,
        west=TILE_WHITE_BED_FOOT_WEST,
        end=TILE_WHITE_BED_FOOT_SOUTH,
    ),
    VILLAGE_YELLOW_BED: _bed_piece(
        VILLAGE_YELLOW_BED,
        "Yellow Bed (Foot)",
        bottom=TILE_BED_DOWN,
        top=TILE_YELLOW_BED_FOOT_UP,
        east=TILE_YELLOW_BED_FOOT_EAST,
        west=TILE_YELLOW_BED_FOOT_WEST,
        end=TILE_YELLOW_BED_FOOT_SOUTH,
    ),
    TNT: BlockType(
        TNT,
        "TNT",
        True,
        True,
        RENDER_OPAQUE,
        (
            TILE_TNT_SIDE,
            TILE_TNT_SIDE,
            TILE_TNT_BOTTOM,
            TILE_TNT_TOP,
            TILE_TNT_SIDE,
            TILE_TNT_SIDE,
        ),
        yaw_rotatable=False,
        category="Building",
    ),
    OAK_DOOR_TOP: _door_piece(
        OAK_DOOR_TOP, "Oak Door (Upper)", TILE_OAK_DOOR_TOP, open_state=False,
    ),
    OAK_DOOR_OPEN: _door_piece(
        OAK_DOOR_OPEN, "Oak Door (Lower, Open)", TILE_OAK_DOOR_BOTTOM, open_state=True,
    ),
    OAK_DOOR_TOP_OPEN: _door_piece(
        OAK_DOOR_TOP_OPEN, "Oak Door (Upper, Open)", TILE_OAK_DOOR_TOP, open_state=True,
    ),
    BED_HEAD: _bed_piece(
        BED_HEAD,
        "Red Bed (Head)",
        bottom=TILE_BED_DOWN,
        top=TILE_RED_BED_HEAD_UP,
        east=TILE_RED_BED_HEAD_EAST,
        west=TILE_RED_BED_HEAD_WEST,
        end=TILE_BED_HEAD_NORTH,
    ),
    VILLAGE_WHITE_BED_HEAD: _bed_piece(
        VILLAGE_WHITE_BED_HEAD,
        "White Bed (Head)",
        bottom=TILE_BED_DOWN,
        top=TILE_WHITE_BED_HEAD_UP,
        east=TILE_WHITE_BED_HEAD_EAST,
        west=TILE_WHITE_BED_HEAD_WEST,
        end=TILE_BED_HEAD_NORTH,
    ),
    VILLAGE_YELLOW_BED_HEAD: _bed_piece(
        VILLAGE_YELLOW_BED_HEAD,
        "Yellow Bed (Head)",
        bottom=TILE_BED_DOWN,
        top=TILE_YELLOW_BED_HEAD_UP,
        east=TILE_YELLOW_BED_HEAD_EAST,
        west=TILE_YELLOW_BED_HEAD_WEST,
        end=TILE_BED_HEAD_NORTH,
    ),
    BASALT: BlockType(
        BASALT, "Basalt", True, True, RENDER_OPAQUE,
        (TILE_BASALT_SIDE, TILE_BASALT_SIDE, TILE_BASALT_TOP,
         TILE_BASALT_TOP, TILE_BASALT_SIDE, TILE_BASALT_SIDE),
        category="Nether",
    ),
    BLACKSTONE: BlockType(
        BLACKSTONE, "Blackstone", True, True, RENDER_OPAQUE,
        (TILE_BLACKSTONE_SIDE, TILE_BLACKSTONE_SIDE, TILE_BLACKSTONE_TOP,
         TILE_BLACKSTONE_TOP, TILE_BLACKSTONE_SIDE, TILE_BLACKSTONE_SIDE),
        category="Nether",
    ),
    POLISHED_BLACKSTONE_BRICKS: _cube(
        POLISHED_BLACKSTONE_BRICKS, "Polished Blackstone Bricks",
        TILE_POLISHED_BLACKSTONE_BRICKS, category="Nether",
    ),
    GILDED_BLACKSTONE: _cube(
        GILDED_BLACKSTONE, "Gilded Blackstone", TILE_GILDED_BLACKSTONE,
        category="Nether",
    ),
    WARPED_NYLIUM: BlockType(
        WARPED_NYLIUM, "Warped Nylium", True, True, RENDER_OPAQUE,
        (TILE_WARPED_NYLIUM_SIDE, TILE_WARPED_NYLIUM_SIDE, TILE_NETHERRACK,
         TILE_WARPED_NYLIUM_TOP, TILE_WARPED_NYLIUM_SIDE,
         TILE_WARPED_NYLIUM_SIDE),
        category="Nether",
    ),
    WARPED_STEM: BlockType(
        WARPED_STEM, "Warped Stem", True, True, RENDER_OPAQUE,
        (TILE_WARPED_STEM_SIDE, TILE_WARPED_STEM_SIDE, TILE_WARPED_STEM_TOP,
         TILE_WARPED_STEM_TOP, TILE_WARPED_STEM_SIDE, TILE_WARPED_STEM_SIDE),
        category="Nether",
    ),
    WARPED_PLANKS: _cube(
        WARPED_PLANKS, "Warped Planks", TILE_WARPED_PLANKS, category="Nether",
    ),
    WARPED_WART_BLOCK: _cube(
        WARPED_WART_BLOCK, "Warped Wart Block", TILE_WARPED_WART_BLOCK,
        category="Nether",
    ),
    SHROOMLIGHT: _cube(
        SHROOMLIGHT, "Shroomlight", TILE_SHROOMLIGHT, category="Nether",
    ),
    CRIMSON_NYLIUM: BlockType(
        CRIMSON_NYLIUM, "Crimson Nylium", True, True, RENDER_OPAQUE,
        (TILE_CRIMSON_NYLIUM_SIDE, TILE_CRIMSON_NYLIUM_SIDE, TILE_NETHERRACK,
         TILE_CRIMSON_NYLIUM_TOP, TILE_CRIMSON_NYLIUM_SIDE,
         TILE_CRIMSON_NYLIUM_SIDE),
        category="Nether",
    ),
    CRIMSON_STEM: BlockType(
        CRIMSON_STEM, "Crimson Stem", True, True, RENDER_OPAQUE,
        (TILE_CRIMSON_STEM_SIDE, TILE_CRIMSON_STEM_SIDE,
         TILE_CRIMSON_STEM_TOP, TILE_CRIMSON_STEM_TOP,
         TILE_CRIMSON_STEM_SIDE, TILE_CRIMSON_STEM_SIDE),
        category="Nether",
    ),
    CRIMSON_PLANKS: _cube(
        CRIMSON_PLANKS, "Crimson Planks", TILE_CRIMSON_PLANKS, category="Nether",
    ),
    NETHER_WART_BLOCK: _cube(
        NETHER_WART_BLOCK, "Nether Wart Block", TILE_NETHER_WART_BLOCK,
        category="Nether",
    ),
    MAGMA_BLOCK: _cube(MAGMA_BLOCK, "Magma Block", TILE_MAGMA, category="Nether"),
    SOUL_SOIL: _cube(SOUL_SOIL, "Soul Soil", TILE_SOUL_SOIL, category="Nether"),
    SPAWNER: _cube(
        SPAWNER, "Spawner", TILE_SPAWNER, category="Nether",
        occludes=False, yaw_rotatable=False,
    ),
    WITHER_SKELETON_SKULL: BlockType(
        WITHER_SKELETON_SKULL, "Wither Skeleton Skull", True, False,
        RENDER_OPAQUE,
        (TILE_WITHER_SKELETON_SKULL_SIDE, TILE_WITHER_SKELETON_SKULL_SIDE,
         TILE_WITHER_SKELETON_SKULL_TOP, TILE_WITHER_SKELETON_SKULL_TOP,
         TILE_WITHER_SKELETON_SKULL_FRONT, TILE_WITHER_SKELETON_SKULL_BACK),
        shape="skull", category="Nether",
    ),
    POPPY: BlockType(
        POPPY, "Poppy", False, False, RENDER_OPAQUE, _all_faces(TILE_POPPY),
        shape="cross", yaw_rotatable=False, category="Nature",
    ),
    FIRE: BlockType(
        FIRE, "Fire", False, False, RENDER_NONE, _all_faces(TILE_LAVA),
        shape="fire", yaw_rotatable=False, category="Hidden",
    ),
    QUARTZ_BLOCK: BlockType(
        QUARTZ_BLOCK, "Quartz Block", True, True, RENDER_OPAQUE,
        (TILE_QUARTZ_BLOCK_SIDE, TILE_QUARTZ_BLOCK_SIDE,
         TILE_QUARTZ_BLOCK_TOP, TILE_QUARTZ_BLOCK_TOP,
         TILE_QUARTZ_BLOCK_SIDE, TILE_QUARTZ_BLOCK_SIDE),
        category="Nether",
    ),
    RAIL: BlockType(
        RAIL, "Rail", False, False, RENDER_OPAQUE, _all_faces(TILE_RAIL),
        shape="rail", category="Building",
    ),
    COBWEB: BlockType(
        COBWEB, "Cobweb", False, False, RENDER_OPAQUE, _all_faces(TILE_COBWEB),
        shape="cross", yaw_rotatable=False, category="Natural",
    ),
    END_STONE: _cube(END_STONE, "End Stone", TILE_END_STONE, category="End"),
    END_STONE_BRICKS: _cube(END_STONE_BRICKS, "End Stone Bricks", TILE_END_STONE_BRICKS, category="End"),
    PURPUR_BLOCK: _cube(PURPUR_BLOCK, "Purpur Block", TILE_PURPUR_BLOCK, category="End"),
    PURPUR_PILLAR: BlockType(
        PURPUR_PILLAR, "Purpur Pillar", True, True, RENDER_OPAQUE,
        (TILE_PURPUR_PILLAR_SIDE, TILE_PURPUR_PILLAR_SIDE,
         TILE_PURPUR_PILLAR_TOP, TILE_PURPUR_PILLAR_TOP,
         TILE_PURPUR_PILLAR_SIDE, TILE_PURPUR_PILLAR_SIDE), category="End",
    ),
    PURPUR_STAIRS: BlockType(PURPUR_STAIRS, "Purpur Stairs", True, False, RENDER_OPAQUE,
                            _all_faces(TILE_PURPUR_BLOCK), shape="stairs_bottom", category="End"),
    PURPUR_SLAB: BlockType(PURPUR_SLAB, "Purpur Slab", True, False, RENDER_OPAQUE,
                          _all_faces(TILE_PURPUR_BLOCK), shape="slab_bottom", category="End"),
    END_ROD: BlockType(END_ROD, "End Rod", True, False, RENDER_OPAQUE,
                      _all_faces(TILE_END_ROD), shape="end_rod", category="End"),
    CHORUS_PLANT: BlockType(CHORUS_PLANT, "Chorus Plant", True, False, RENDER_OPAQUE,
                           _all_faces(TILE_CHORUS_PLANT), shape="chorus_plant", category="End"),
    CHORUS_FLOWER: BlockType(CHORUS_FLOWER, "Chorus Flower", True, False, RENDER_OPAQUE,
                            _all_faces(TILE_CHORUS_FLOWER), shape="chorus_flower", category="End"),
    END_PORTAL_FRAME: BlockType(
        END_PORTAL_FRAME, "End Portal Frame", True, False, RENDER_OPAQUE,
        (TILE_END_PORTAL_FRAME_SIDE, TILE_END_PORTAL_FRAME_SIDE,
         TILE_END_STONE, TILE_END_PORTAL_FRAME_TOP,
         TILE_END_PORTAL_FRAME_SIDE, TILE_END_PORTAL_FRAME_SIDE),
        shape="end_portal_frame", removable=False, category="End",
    ),
    END_PORTAL_FRAME_EYE: BlockType(
        END_PORTAL_FRAME_EYE, "End Portal Frame (Eye)", True, False, RENDER_OPAQUE,
        (TILE_END_PORTAL_FRAME_SIDE, TILE_END_PORTAL_FRAME_SIDE,
         TILE_END_STONE, TILE_END_PORTAL_FRAME_TOP,
         TILE_END_PORTAL_FRAME_SIDE, TILE_END_PORTAL_FRAME_SIDE),
        shape="end_portal_frame_eye", removable=False, category="Hidden",
    ),
    END_PORTAL: BlockType(END_PORTAL, "End Portal", False, False, RENDER_NONE,
                          _all_faces(TILE_END_STONE), shape="end_portal", removable=False,
                          yaw_rotatable=False, category="Hidden"),
    END_GATEWAY: BlockType(END_GATEWAY, "End Gateway", False, False, RENDER_NONE,
                          _all_faces(TILE_END_STONE), shape="end_gateway", removable=False,
                          yaw_rotatable=False, category="Hidden"),
    SHULKER_BOX: BlockType(
        SHULKER_BOX, "Shulker Box", True, True, RENDER_OPAQUE,
        (TILE_SHULKER_BOX_SIDE, TILE_SHULKER_BOX_EAST,
         TILE_SHULKER_BOX_BOTTOM, TILE_SHULKER_BOX_TOP,
         TILE_SHULKER_BOX_SOUTH, TILE_SHULKER_BOX_NORTH), category="End",
    ),
    ITEM_FRAME: BlockType(ITEM_FRAME, "Item Frame", False, False, RENDER_OPAQUE,
                         _all_faces(TILE_ITEM_FRAME), shape="item_frame", category="End"),
    ITEM_FRAME_ELYTRA: BlockType(ITEM_FRAME_ELYTRA, "Item Frame (Elytra)", False, False,
                                RENDER_OPAQUE, _all_faces(TILE_ITEM_FRAME),
                                shape="item_frame", category="Hidden"),
    DRAGON_EGG: BlockType(DRAGON_EGG, "Dragon Egg", True, False, RENDER_OPAQUE,
                         _all_faces(TILE_DRAGON_EGG), shape="dragon_egg", category="End"),
    END_CRYSTAL: BlockType(END_CRYSTAL, "End Crystal", False, False, RENDER_NONE,
                          _all_faces(TILE_OBSIDIAN), shape="end_crystal", category="End"),
    MAGENTA_STAINED_GLASS: BlockType(
        MAGENTA_STAINED_GLASS, "Magenta Stained Glass", True, False, RENDER_GLASS,
        _all_faces(TILE_MAGENTA_STAINED_GLASS), category="End", yaw_rotatable=False),
    **{
        block_id: BlockType(block_id, label, True, False, RENDER_OPAQUE,
                            _all_faces(TILE_PURPUR_BLOCK), shape=shape, category="Hidden")
        for block_id, label, shape in (
            (PURPUR_STAIRS_TOP, "Purpur Stairs (Top)", "stairs_top"),
            (PURPUR_STAIRS_OUTER_LEFT, "Purpur Stairs (Outer Left)", "stairs_outer_left"),
            (PURPUR_STAIRS_OUTER_RIGHT, "Purpur Stairs (Outer Right)", "stairs_outer_right"),
            (PURPUR_STAIRS_INNER_LEFT, "Purpur Stairs (Inner Left)", "stairs_inner_left"),
            (PURPUR_STAIRS_INNER_RIGHT, "Purpur Stairs (Inner Right)", "stairs_inner_right"),
            (PURPUR_STAIRS_TOP_OUTER_LEFT, "Purpur Stairs (Top Outer Left)", "stairs_top_outer_left"),
            (PURPUR_STAIRS_TOP_OUTER_RIGHT, "Purpur Stairs (Top Outer Right)", "stairs_top_outer_right"),
            (PURPUR_STAIRS_TOP_INNER_LEFT, "Purpur Stairs (Top Inner Left)", "stairs_top_inner_left"),
            (PURPUR_STAIRS_TOP_INNER_RIGHT, "Purpur Stairs (Top Inner Right)", "stairs_top_inner_right"),
            (PURPUR_SLAB_TOP, "Purpur Slab (Top)", "slab_top"),
        )
    },
    PURPUR_PILLAR_HORIZONTAL: BlockType(
        PURPUR_PILLAR_HORIZONTAL, "Purpur Pillar (Horizontal)", True, True, RENDER_OPAQUE,
        (TILE_PURPUR_PILLAR_SIDE, TILE_PURPUR_PILLAR_SIDE,
         TILE_PURPUR_PILLAR_SIDE, TILE_PURPUR_PILLAR_SIDE,
         TILE_PURPUR_PILLAR_TOP, TILE_PURPUR_PILLAR_TOP), category="Hidden"),
    END_ROD_HORIZONTAL: BlockType(
        END_ROD_HORIZONTAL, "End Rod (Horizontal)", True, False, RENDER_OPAQUE,
        _all_faces(TILE_END_ROD), shape="end_rod_horizontal", category="Hidden"),
    MAGENTA_WALL_BANNER: BlockType(
        MAGENTA_WALL_BANNER, "Magenta End City Banner", False, False, RENDER_OPAQUE,
        _all_faces(TILE_END_CITY_DECOR), shape="magenta_wall_banner", category="End"),
    DRAGON_WALL_HEAD: BlockType(
        DRAGON_WALL_HEAD, "Dragon Head", True, False, RENDER_OPAQUE,
        _all_faces(TILE_END_CITY_DECOR), shape="dragon_wall_head", category="End"),
    MISSING_BLOCK: BlockType(MISSING_BLOCK, "Missing chunk", True, True, RENDER_NONE, _all_faces(TILE_BEDROCK), removable=False, yaw_rotatable=False, category="Hidden"),
}

# Mining/crafting code can fold generated model-only states back to an existing
# inventory block.  The world keeps the richer state ID while it is placed;
# its collectible drop remains compatible with the established item registry.
INTERNAL_BLOCK_BASE_ITEMS: Final[dict[int, int | None]] = {
    OAK_STAIRS: PLANKS,
    OAK_STAIRS_TOP: PLANKS,
    OAK_STAIRS_OUTER_LEFT: PLANKS,
    OAK_STAIRS_OUTER_RIGHT: PLANKS,
    COBBLESTONE_STAIRS: COBBLESTONE,
    COBBLESTONE_STAIRS_TOP: COBBLESTONE,
    SMOOTH_STONE_SLAB: STONE,
    COBBLESTONE_SLAB: COBBLESTONE,
    GLASS_PANE: GLASS,
    OAK_DOOR_TOP: OAK_DOOR,
    OAK_DOOR_OPEN: OAK_DOOR,
    OAK_DOOR_TOP_OPEN: OAK_DOOR,
    OAK_FENCE_POST: PLANKS,
    OAK_FENCE_END: PLANKS,
    OAK_FENCE_STRAIGHT: PLANKS,
    OAK_LOG_HORIZONTAL: LOG,
    COBBLESTONE_WALL: COBBLESTONE,
    COBBLESTONE_WALL_END: COBBLESTONE,
    VILLAGE_WALL_TORCH: VILLAGE_TORCH,
    VILLAGE_PRESSURE_PLATE: PLANKS,
    VILLAGE_LADDER: PLANKS,
    VILLAGE_IRON_BARS: IRON_BLOCK,
    VILLAGE_GRINDSTONE: CRAFTING_TABLE,
    VILLAGE_LECTERN: BOOKSHELF,
    VILLAGE_BREWING_STAND: COBBLESTONE,
    VILLAGE_WHITE_BED: BED,
    VILLAGE_YELLOW_BED: BED,
    BED_HEAD: BED,
    VILLAGE_WHITE_BED_HEAD: BED,
    VILLAGE_YELLOW_BED_HEAD: BED,
    END_PORTAL_FRAME_EYE: END_PORTAL_FRAME,
    END_PORTAL: None,
    END_GATEWAY: None,
    ITEM_FRAME_ELYTRA: ITEM_FRAME,
    **{block_id: PURPUR_STAIRS for block_id in (
        PURPUR_STAIRS_TOP, PURPUR_STAIRS_OUTER_LEFT, PURPUR_STAIRS_OUTER_RIGHT,
        PURPUR_STAIRS_INNER_LEFT, PURPUR_STAIRS_INNER_RIGHT,
        PURPUR_STAIRS_TOP_OUTER_LEFT, PURPUR_STAIRS_TOP_OUTER_RIGHT,
        PURPUR_STAIRS_TOP_INNER_LEFT, PURPUR_STAIRS_TOP_INNER_RIGHT,
    )},
    PURPUR_SLAB_TOP: PURPUR_SLAB,
    PURPUR_PILLAR_HORIZONTAL: PURPUR_PILLAR,
    END_ROD_HORIZONTAL: END_ROD,
}


def base_item_block_id(block_id: int) -> int | None:
    """Return the placeable inventory block represented by a model-only ID."""

    value = int(block_id)
    if value in INTERNAL_BLOCK_BASE_ITEMS:
        return INTERNAL_BLOCK_BASE_ITEMS[value]
    return value if value in BUILDABLE_BLOCK_IDS else None

# Creative inventory order.  Nine entries are shown at a time in the hotbar.
BUILDABLE_BLOCK_IDS: Final[tuple[int, ...]] = (
    GRASS, DIRT, STONE, COBBLESTONE, SAND, PLANKS, LOG, LEAVES, WATER,
    BRICK, GLASS, STONE_BRICKS, MOSSY_COBBLE, SPRUCE_PLANKS, SPRUCE_LOG,
    SPRUCE_LEAVES, PATH, FARMLAND, HAY_BALE, BOOKSHELF, CRAFTING_TABLE,
    FURNACE, COAL_ORE, IRON_ORE, GOLD_ORE, DIAMOND_ORE, SNOW, SANDSTONE,
    SANDSTONE_BRICKS, CLAY, CACTUS, PUMPKIN, JACK_O_LANTERN, GLOWSTONE,
    OBSIDIAN, GRAVEL, WOOL, RED_WOOL, BLUE_WOOL, GREEN_WOOL, BLACK_WOOL,
    IRON_BLOCK, GOLD_BLOCK, DIAMOND_BLOCK, EMERALD_BLOCK, DARK_PLANKS,
    DARK_LOG, DARK_LEAVES, PACKED_MUD, TERRACOTTA, MOSSY_STONE_BRICKS,
    CRACKED_STONE_BRICKS, LAMP_BLOCK,
    NETHERRACK, SOUL_SAND, NETHER_BRICKS, LAVA, CHEST, BED, TNT, OAK_DOOR,
    BASALT, BLACKSTONE, POLISHED_BLACKSTONE_BRICKS, GILDED_BLACKSTONE,
    WARPED_NYLIUM, WARPED_STEM, WARPED_WART_BLOCK, SHROOMLIGHT,
    CRIMSON_NYLIUM, CRIMSON_STEM, NETHER_WART_BLOCK, MAGMA_BLOCK, SOUL_SOIL,
    SPAWNER, WITHER_SKELETON_SKULL, NETHER_GOLD_ORE,
    WARPED_PLANKS, CRIMSON_PLANKS,
    POPPY,
    QUARTZ_BLOCK,
    RAIL, COBWEB,
    END_STONE, END_STONE_BRICKS, PURPUR_BLOCK, PURPUR_PILLAR,
    PURPUR_STAIRS, PURPUR_SLAB, END_ROD, CHORUS_PLANT, CHORUS_FLOWER,
    END_PORTAL_FRAME, SHULKER_BOX, ITEM_FRAME, DRAGON_EGG, END_CRYSTAL,
    EMERALD_ORE, VILLAGE_TORCH,
    MAGENTA_STAINED_GLASS, MAGENTA_WALL_BANNER, DRAGON_WALL_HEAD,
)

KEY_TO_BLOCK_ID: Final[dict[str, int]] = {
    str(index + 1): block_id for index, block_id in enumerate(BUILDABLE_BLOCK_IDS[:9])
}

_FACE_NORMALS: Final[tuple[tuple[int, int, int], ...]] = (
    (-1, 0, 0), (1, 0, 0), (0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1),
)
_NORMAL_TO_FACE: Final[dict[tuple[int, int, int], int]] = {
    normal: index for index, normal in enumerate(_FACE_NORMALS)
}


def get_block_type(block_id: int) -> BlockType:
    try:
        return BLOCK_TYPES[int(block_id)]
    except KeyError as exc:
        raise ValueError(f"Unknown block ID: {block_id}") from exc


def is_solid_block(block_id: int) -> bool:
    block = BLOCK_TYPES.get(int(block_id))
    return bool(block and block.solid)


def is_occluding_block(block_id: int) -> bool:
    block = BLOCK_TYPES.get(int(block_id))
    return bool(block and block.occludes)


def is_targetable_block(block_id: int) -> bool:
    block = BLOCK_TYPES.get(int(block_id))
    return bool(block and (block.renderable or block.block_id in (FIRE, END_CRYSTAL)))


def render_group_for(block_id: int) -> int:
    block = BLOCK_TYPES.get(int(block_id))
    return RENDER_NONE if block is None else block.render_group


def _world_face_to_local_face(world_face: int, yaw: int) -> int:
    """Map a world-facing side back into the block's local yaw frame."""

    if world_face in (FACE_NEG_Y, FACE_POS_Y):
        return world_face

    x, _y, z = _FACE_NORMALS[world_face]
    rotation = int(yaw) & 3
    if rotation == 1:
        local_x, local_z = -z, x
    elif rotation == 2:
        local_x, local_z = -x, -z
    elif rotation == 3:
        local_x, local_z = z, -x
    else:
        local_x, local_z = x, z
    return _NORMAL_TO_FACE[(local_x, 0, local_z)]


def tile_for_world_face(block_id: int, world_face: int, yaw: int = 0) -> int:
    block = get_block_type(block_id)
    local_face = _world_face_to_local_face(int(world_face), int(yaw))
    return block.tiles[local_face]


def uv_rotation_for_world_face(block_id: int, world_face: int, yaw: int = 0) -> int:
    block = get_block_type(block_id)
    if not block.yaw_rotatable:
        return 0
    if world_face in (FACE_NEG_Y, FACE_POS_Y):
        return int(yaw) & 3
    return 0


def validate_registry() -> None:
    for block_id, block in BLOCK_TYPES.items():
        if block.block_id != block_id:
            raise ValueError(f"Block registry key mismatch for {block.name}")
        if not 0 <= block_id <= 255:
            raise ValueError(f"Block ID {block_id} does not fit one byte")
        if len(block.tiles) != FACE_COUNT:
            raise ValueError(f"Block {block.name} has an invalid face tuple")
        for tile in block.tiles:
            if not 0 <= tile <= MAX_ATLAS_TILE_INDEX:
                raise ValueError(f"Block {block.name} references invalid atlas tile {tile}")
    if len(set(BUILDABLE_BLOCK_IDS)) != len(BUILDABLE_BLOCK_IDS):
        raise ValueError("BUILDABLE_BLOCK_IDS contains duplicates")
    for internal_id, base_id in INTERNAL_BLOCK_BASE_ITEMS.items():
        if internal_id not in BLOCK_TYPES:
            raise ValueError(f"Unknown internal village block ID {internal_id}")
        if internal_id in BUILDABLE_BLOCK_IDS:
            raise ValueError(f"Internal village block {internal_id} is buildable")
        if base_id is not None and base_id not in BUILDABLE_BLOCK_IDS:
            raise ValueError(
                f"Internal village block {internal_id} maps to non-buildable {base_id}"
            )


validate_registry()
