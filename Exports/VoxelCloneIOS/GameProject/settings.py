"""Central settings for the low-overhead Ursina voxel engine.

The default profile targets desktop and Mac hardware.  Set
``VOXEL_PROFILE=rpi`` before launching for the smaller Raspberry Pi work
budgets and view distance.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ASSET_DIR = BASE_DIR / "assets"
TEXTURE_DIR = ASSET_DIR / "textures"
ATLAS_PATH = TEXTURE_DIR / "block_atlas.png"
UI_TEXTURE_DIR = TEXTURE_DIR / "ui"
CURSOR_PATH = UI_TEXTURE_DIR / "rpi_crosshair.png"
HEART_FULL_PATH = UI_TEXTURE_DIR / "heart_full.png"
HEART_HALF_PATH = UI_TEXTURE_DIR / "heart_half.png"
HEART_EMPTY_PATH = UI_TEXTURE_DIR / "heart_empty.png"
PROJECTILE_TEXTURE_DIR = TEXTURE_DIR / "projectiles"
PROJECTILE_ARROW_PATH = PROJECTILE_TEXTURE_DIR / "arrow.png"
ITEM_TEXTURE_DIR = TEXTURE_DIR / "items"
ITEM_TEXTURE_PATHS = {
    "flint_and_steel": ITEM_TEXTURE_DIR / "flint_and_steel.png",
    "arrow": ITEM_TEXTURE_DIR / "arrow.png",
    "bow": ITEM_TEXTURE_DIR / "bow.png",
    "boat": ITEM_TEXTURE_DIR / "boat.png",
    "bow_pulling_0": ITEM_TEXTURE_DIR / "bow_pulling_0.png",
    "bow_pulling_1": ITEM_TEXTURE_DIR / "bow_pulling_1.png",
    "bow_pulling_2": ITEM_TEXTURE_DIR / "bow_pulling_2.png",
    "flint": ITEM_TEXTURE_DIR / "flint.png",
    "bread": ITEM_TEXTURE_DIR / "bread.png",
    "apple": ITEM_TEXTURE_DIR / "apple.png",
    "emerald": ITEM_TEXTURE_DIR / "emerald.png",
    "iron_ingot": ITEM_TEXTURE_DIR / "iron_ingot.png",
    "potato": ITEM_TEXTURE_DIR / "potato.png",
    "wheat": ITEM_TEXTURE_DIR / "wheat.png",
    "stick": ITEM_TEXTURE_DIR / "stick.png",
    "coal": ITEM_TEXTURE_DIR / "coal.png",
    "charcoal": ITEM_TEXTURE_DIR / "charcoal.png",
    "cooked_beef": ITEM_TEXTURE_DIR / "cooked_beef.png",
    "cooked_porkchop": ITEM_TEXTURE_DIR / "cooked_porkchop.png",
    "cooked_mutton": ITEM_TEXTURE_DIR / "cooked_mutton.png",
    "cooked_chicken": ITEM_TEXTURE_DIR / "cooked_chicken.png",
    "baked_potato": ITEM_TEXTURE_DIR / "baked_potato.png",
    "green_dye": ITEM_TEXTURE_DIR / "green_dye.png",
    "nether_brick": ITEM_TEXTURE_DIR / "nether_brick.png",
    "brick": ITEM_TEXTURE_DIR / "brick.png",
    "iron_nugget": ITEM_TEXTURE_DIR / "iron_nugget.png",
    "raw_iron": ITEM_TEXTURE_DIR / "raw_iron.png",
    "raw_gold": ITEM_TEXTURE_DIR / "raw_gold.png",
    "gold_ingot": ITEM_TEXTURE_DIR / "gold_ingot.png",
    "gold_nugget": ITEM_TEXTURE_DIR / "gold_nugget.png",
    "diamond": ITEM_TEXTURE_DIR / "diamond.png",
    "empty_bucket": ITEM_TEXTURE_DIR / "bucket.png",
    "water_bucket": ITEM_TEXTURE_DIR / "water_bucket.png",
    "lava_bucket": ITEM_TEXTURE_DIR / "lava_bucket.png",
    "wooden_pickaxe": ITEM_TEXTURE_DIR / "wooden_pickaxe.png",
    "stone_pickaxe": ITEM_TEXTURE_DIR / "stone_pickaxe.png",
    "iron_pickaxe": ITEM_TEXTURE_DIR / "iron_pickaxe.png",
    "diamond_pickaxe": ITEM_TEXTURE_DIR / "diamond_pickaxe.png",
    "wooden_axe": ITEM_TEXTURE_DIR / "wooden_axe.png",
    "stone_axe": ITEM_TEXTURE_DIR / "stone_axe.png",
    "iron_axe": ITEM_TEXTURE_DIR / "iron_axe.png",
    "diamond_axe": ITEM_TEXTURE_DIR / "diamond_axe.png",
    "wooden_shovel": ITEM_TEXTURE_DIR / "wooden_shovel.png",
    "stone_shovel": ITEM_TEXTURE_DIR / "stone_shovel.png",
    "iron_shovel": ITEM_TEXTURE_DIR / "iron_shovel.png",
    "diamond_shovel": ITEM_TEXTURE_DIR / "diamond_shovel.png",
    "wooden_hoe": ITEM_TEXTURE_DIR / "wooden_hoe.png",
    "stone_hoe": ITEM_TEXTURE_DIR / "stone_hoe.png",
    "iron_hoe": ITEM_TEXTURE_DIR / "iron_hoe.png",
    "diamond_hoe": ITEM_TEXTURE_DIR / "diamond_hoe.png",
    "wooden_sword": ITEM_TEXTURE_DIR / "wooden_sword.png",
    "stone_sword": ITEM_TEXTURE_DIR / "stone_sword.png",
    "iron_sword": ITEM_TEXTURE_DIR / "iron_sword.png",
    "diamond_sword": ITEM_TEXTURE_DIR / "diamond_sword.png",
    "shears": ITEM_TEXTURE_DIR / "shears.png",
    "raw_beef": ITEM_TEXTURE_DIR / "beef.png",
    "leather": ITEM_TEXTURE_DIR / "leather.png",
    "raw_porkchop": ITEM_TEXTURE_DIR / "porkchop.png",
    "raw_mutton": ITEM_TEXTURE_DIR / "mutton.png",
    "raw_chicken": ITEM_TEXTURE_DIR / "chicken.png",
    "feather": ITEM_TEXTURE_DIR / "feather.png",
    "egg": ITEM_TEXTURE_DIR / "egg.png",
    "rotten_flesh": ITEM_TEXTURE_DIR / "rotten_flesh.png",
    "bone": ITEM_TEXTURE_DIR / "bone.png",
    "gunpowder": ITEM_TEXTURE_DIR / "gunpowder.png",
    "string": ITEM_TEXTURE_DIR / "string.png",
    "spider_eye": ITEM_TEXTURE_DIR / "spider_eye.png",
    "ender_pearl": ITEM_TEXTURE_DIR / "ender_pearl.png",
    "blaze_rod": ITEM_TEXTURE_DIR / "blaze_rod.png",
    "blaze_powder": ITEM_TEXTURE_DIR / "blaze_powder.png",
    "blaze_spawn_egg": ITEM_TEXTURE_DIR / "blaze_spawn_egg.png",
    "silverfish_spawn_egg": ITEM_TEXTURE_DIR / "silverfish_spawn_egg.png",
    "crossbow": ITEM_TEXTURE_DIR / "crossbow.png",
    "golden_axe": ITEM_TEXTURE_DIR / "golden_axe.png",
    "golden_sword": ITEM_TEXTURE_DIR / "golden_sword.png",
    "nether_star": ITEM_TEXTURE_DIR / "nether_star.png",
    "wither_skeleton_skull": ITEM_TEXTURE_DIR / "wither_skeleton_skull.png",
    "magma_cream": ITEM_TEXTURE_DIR / "magma_cream.png",
    "poppy": ITEM_TEXTURE_DIR / "poppy.png",
    "milk_bucket": ITEM_TEXTURE_DIR / "milk_bucket.png",
    "paper": ITEM_TEXTURE_DIR / "paper.png",
    "book": ITEM_TEXTURE_DIR / "book.png",
    "carrot": ITEM_TEXTURE_DIR / "carrot.png",
    "tnt": ITEM_TEXTURE_DIR / "tnt.png",
    "oak_door": ITEM_TEXTURE_DIR / "oak_door.png",
    **{
        f"{material}_{piece}": ITEM_TEXTURE_DIR / f"{material}_{piece}.png"
        for material in ("leather", "golden", "chainmail", "iron", "diamond")
        for piece in ("helmet", "chestplate", "leggings", "boots")
    },
}

# Keep object textures as standalone assets for inventory/viewmodel overlays as
# well as copying their block-facing variants into the expanded atlas.  Face
# materials are rebuilt render data (not save data), so the 16-bit map can use
# all 256 atlas cells without changing world-edit compatibility.
BLOCK_OBJECT_TEXTURE_DIR = TEXTURE_DIR / "blocks"
BLOCK_OBJECT_TEXTURE_PATHS = {
    name: BLOCK_OBJECT_TEXTURE_DIR / f"{name}.png"
    for name in (
        "tnt_bottom", "tnt_side", "tnt_top",
        "oak_door_bottom", "oak_door_top", "iron_bars", "torch",
        "lantern", "lantern_animated",
        "bed_down", "bed_head_north",
        "red_bed_foot_east", "red_bed_foot_south", "red_bed_foot_up",
        "red_bed_foot_west", "red_bed_head_east", "red_bed_head_up",
        "red_bed_head_west",
        "white_bed_foot_east", "white_bed_foot_south", "white_bed_foot_up",
        "white_bed_foot_west", "white_bed_head_east", "white_bed_head_up",
        "white_bed_head_west",
        "yellow_bed_foot_east", "yellow_bed_foot_south",
        "yellow_bed_foot_up", "yellow_bed_foot_west",
        "yellow_bed_head_east", "yellow_bed_head_up",
        "yellow_bed_head_west",
        "furnace_side", "furnace_top", "hay_block_top", "cactus_top",
        "cactus_bottom", "pumpkin_top", "mossy_stone_bricks",
        "cracked_stone_bricks", "ladder", "grindstone_side",
        "grindstone_round", "grindstone_pivot", "lectern_base",
        "lectern_front", "lectern_sides", "lectern_top", "brewing_stand",
        "brewing_stand_base", "smooth_stone", "spruce_log_top",
        "dark_oak_log_top",
    )
}
GUI_TEXTURE_DIR = TEXTURE_DIR / "gui"
GUI_TEXTURE_PATHS = {
    "slot": GUI_TEXTURE_DIR / "slot.png",
    "slot_highlight_back": GUI_TEXTURE_DIR / "slot_highlight_back.png",
    "slot_highlight_front": GUI_TEXTURE_DIR / "slot_highlight_front.png",
    "armor_slot_helmet": GUI_TEXTURE_DIR / "armor_slot_helmet.png",
    "armor_slot_chestplate": GUI_TEXTURE_DIR / "armor_slot_chestplate.png",
    "armor_slot_leggings": GUI_TEXTURE_DIR / "armor_slot_leggings.png",
    "armor_slot_boots": GUI_TEXTURE_DIR / "armor_slot_boots.png",
    "inventory": GUI_TEXTURE_DIR / "inventory.png",
    "chest": GUI_TEXTURE_DIR / "chest.png",
    "crafting_table": GUI_TEXTURE_DIR / "crafting_table.png",
    "furnace": GUI_TEXTURE_DIR / "furnace.png",
    "furnace_lit_progress": GUI_TEXTURE_DIR / "furnace_lit_progress.png",
    "furnace_burn_progress": GUI_TEXTURE_DIR / "furnace_burn_progress.png",
    "villager": GUI_TEXTURE_DIR / "villager.png",
    "merchant_offer": GUI_TEXTURE_DIR / "merchant_offer.png",
    "merchant_offer_highlighted": GUI_TEXTURE_DIR / "merchant_offer_highlighted.png",
    "merchant_offer_disabled": GUI_TEXTURE_DIR / "merchant_offer_disabled.png",
    "merchant_trade_arrow": GUI_TEXTURE_DIR / "merchant_trade_arrow.png",
    "merchant_out_of_stock": GUI_TEXTURE_DIR / "merchant_out_of_stock.png",
    "merchant_scrollbar": GUI_TEXTURE_DIR / "merchant_scrollbar.png",
    "merchant_scrollbar_disabled": GUI_TEXTURE_DIR / "merchant_scrollbar_disabled.png",
}
ARMOR_TEXTURE_DIR = TEXTURE_DIR / "armor"
ARMOR_LAYER_PATHS = {
    **{
        f"{material}_layer_1": ARMOR_TEXTURE_DIR
        / f"{'gold' if material == 'golden' else material}_layer_1.png"
        for material in ("leather", "golden", "chainmail", "iron", "diamond")
    },
    **{
        f"{material}_layer_2": ARMOR_TEXTURE_DIR
        / f"{'gold' if material == 'golden' else material}_layer_2.png"
        for material in ("leather", "golden", "chainmail", "iron", "diamond")
    },
    "leather_layer_1_overlay": ARMOR_TEXTURE_DIR / "leather_layer_1_overlay.png",
    "leather_layer_2_overlay": ARMOR_TEXTURE_DIR / "leather_layer_2_overlay.png",
}
ARMOR_HUD_PATHS = {
    state: UI_TEXTURE_DIR / f"armor_{state}.png"
    for state in ("empty", "half", "full")
}
VILLAGER_TEXTURE_DIR = TEXTURE_DIR / "villagers"
VILLAGER_PROFESSION_TEXTURE_PATHS = {
    profession: VILLAGER_TEXTURE_DIR / f"{profession}.png"
    for profession in (
        "armorer", "butcher", "cartographer", "cleric", "farmer",
        "fisherman", "fletcher", "leatherworker", "librarian", "mason",
        "nitwit", "shepherd", "toolsmith", "weaponsmith",
    )
}
PLAYER_TEXTURE_DIR = TEXTURE_DIR / "player"
PLAYER_HAND_TEXTURE_PATH = PLAYER_TEXTURE_DIR / "hand.png"
EFFECT_TEXTURE_DIR = TEXTURE_DIR / "effects"
FIRE_ANIMATION_TEXTURE_PATHS = {
    layer: tuple(
        EFFECT_TEXTURE_DIR / layer / f"frame_{frame:02d}.png"
        for frame in range(32)
    )
    for layer in ("fire_0", "fire_1")
}
SOUL_FIRE_ANIMATION_TEXTURE_PATHS = {
    layer: tuple(
        EFFECT_TEXTURE_DIR / layer / f"frame_{frame:02d}.png"
        for frame in range(32)
    )
    for layer in ("soul_fire_0", "soul_fire_1")
}
AUDIO_DIR = ASSET_DIR / "audio"
OVERWORLD_MUSIC_PATH = AUDIO_DIR / "overworld_ambient.wav"
NETHER_MUSIC_PATH = AUDIO_DIR / "nether_ambient.wav"
END_MUSIC_PATH = AUDIO_DIR / "end_ambient.wav"
END_DRAGON_MUSIC_PATH = AUDIO_DIR / "dragon_ambient.wav"
# Cool, low contrast lighting for the floating islands.
END_FOG_COLOR = (41, 34, 56)
END_AMBIENT_COLOR = (181, 177, 209)
END_FOG_START = 21.0
END_FOG_END = 126.0
END_WORLD_BRIGHTNESS = 0.81
END_SKY_TEXTURE_PATH = TEXTURE_DIR / "environment" / "end_sky.png"
END_OBJECT_TEXTURE_PATHS = {
    "end_sky": END_SKY_TEXTURE_PATH,
    "shulker_bullet": TEXTURE_DIR / "projectiles" / "shulker_bullet.png",
    **{name: TEXTURE_DIR / "objects" / f"{name}.png" for name in (
        "end_portal", "end_gateway_beam", "end_crystal", "end_crystal_beam", "elytra",
    )},
}
ELYTRA_TEXTURE_PATH = END_OBJECT_TEXTURE_PATHS["elytra"]
ITEM_TEXTURE_PATHS.update({
    name: ITEM_TEXTURE_DIR / f"{name}.png" for name in (
        "ender_eye", "shulker_shell", "elytra", "chorus_fruit",
        "popped_chorus_fruit", "end_crystal", "item_frame",
    )
})
GUI_TEXTURE_PATHS["shulker_box"] = GUI_TEXTURE_DIR / "shulker_box.png"
GUI_TEXTURE_PATHS["advancement_toast"] = GUI_TEXTURE_DIR / "advancement_toast.png"
GUI_TEXTURE_PATHS["credits_vignette"] = GUI_TEXTURE_DIR / "credits_vignette.png"
GUI_TEXTURE_PATHS["dragon_victory_icon"] = GUI_TEXTURE_DIR / "dragon_victory_icon.png"
END_TEXT_PATHS = {
    "end": ASSET_DIR / "texts" / "end.txt",
    "credits": ASSET_DIR / "texts" / "credits.json",
    "postcredits": ASSET_DIR / "texts" / "postcredits.txt",
    "advancement": ASSET_DIR / "texts" / "dragon_victory.json",
}
END_TEXT_MANIFEST_PATH = ASSET_DIR / "texts" / "manifest.json"
AUDIO_EFFECT_DIR = AUDIO_DIR / "effects"
SOUND_EFFECT_KEYS = (
    "toast.in", "toast.out",
    "ender_dragon.ambient", "ender_dragon.growl", "ender_dragon.flap",
    "ender_dragon.hurt", "ender_dragon.death", "ender_dragon.shoot",
    "shulker.ambient", "shulker.open", "shulker.close", "shulker.hurt",
    "shulker.hurt_closed", "shulker.death", "shulker.shoot", "shulker.teleport",
    "shulker_bullet.hit", "shulker_bullet.hurt", "end_portal.fill",
    "end_portal.spawn", "end_gateway.spawn", "end_crystal.explode",
    "chorus_fruit.teleport", "chorus_fruit.eat", "elytra.flying",
    "door.open", "door.close", "tnt.primed", "tnt.explode", "item.break",
    "lava.ambient", "lava.pop",
    "cat.ambient", "cat.hurt", "cat.death",
    "chicken.ambient", "chicken.hurt", "chicken.death",
    "cow.ambient", "cow.hurt", "cow.death",
    "creeper.hurt", "creeper.death", "creeper.attack",
    "enderman.ambient", "enderman.hurt", "enderman.death",
    "enderman.attack", "enderman.stare", "enderman.teleport", "ender_pearl.throw",
    "piglin.ambient", "piglin.hurt", "piglin.death", "piglin.attack",
    "zombified_piglin.ambient", "zombified_piglin.hurt",
    "zombified_piglin.death", "zombified_piglin.attack",
    "hoglin.ambient", "hoglin.hurt", "hoglin.death", "hoglin.attack",
    "zoglin.ambient", "zoglin.hurt", "zoglin.death", "zoglin.attack",
    "magma_cube.ambient", "magma_cube.hurt", "magma_cube.death",
    "magma_cube.attack",
    "strider.ambient", "strider.hurt", "strider.death",
    "blaze.ambient", "blaze.hurt", "blaze.death", "blaze.attack",
    "iron_golem.ambient", "iron_golem.hurt", "iron_golem.death",
    "iron_golem.attack",
    "pig.ambient", "pig.hurt", "pig.death",
    "sheep.ambient", "sheep.hurt", "sheep.death",
    "skeleton.ambient", "skeleton.hurt", "skeleton.death",
    "skeleton.attack",
    "silverfish.ambient", "silverfish.hurt", "silverfish.death", "silverfish.step",
    "villager.ambient", "villager.hurt", "villager.death",
    "villager.trade", "villager.yes", "villager.no",
    "wolf.ambient", "wolf.hurt", "wolf.death", "wolf.growl", "wolf.attack",
    "zombie.ambient", "zombie.hurt", "zombie.death", "zombie.attack",
)
SOUND_EFFECT_PATHS = {
    key: AUDIO_EFFECT_DIR / f"{key.replace('.', '_')}.wav"
    for key in SOUND_EFFECT_KEYS
}
SAVE_PATH = BASE_DIR / "world_edits.vxe"

PROFILE = os.environ.get("VOXEL_PROFILE", "desktop").strip().lower()
if PROFILE not in {"rpi", "desktop"}:
    raise ValueError("VOXEL_PROFILE must be either 'rpi' or 'desktop'")


def resolve_render_distance(profile: str, override: str | int | None = None) -> int:
    """Return a validated chunk render distance for a launch profile.

    ``VOXEL_RENDER_DISTANCE`` is intentionally a launch-time setting: the
    streamer imports the value once and can then size all data, LOD and camera
    margins consistently.  This also gives fast machines an explicit option
    without silently making the Raspberry Pi profile more expensive.
    """

    profile_name = str(profile).strip().lower()
    defaults = {"rpi": 2, "desktop": 8}
    if profile_name not in defaults:
        raise ValueError("profile must be either 'rpi' or 'desktop'")
    if override is None or str(override).strip() == "":
        return defaults[profile_name]
    try:
        value = int(str(override).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("VOXEL_RENDER_DISTANCE must be a whole number") from exc
    if not RENDER_DISTANCE_MIN <= value <= RENDER_DISTANCE_MAX:
        raise ValueError(
            "VOXEL_RENDER_DISTANCE must be between "
            f"{RENDER_DISTANCE_MIN} and {RENDER_DISTANCE_MAX} chunks"
        )
    return value

# ---------------------------------------------------------------------------
# Compact world representation
# ---------------------------------------------------------------------------
CHUNK_SIZE_X = 16
# Full-size End City towers need vertical room above the existing terrain.
# Deterministic Overworld/Nether generation retains its original height so
# extending storage cannot reshape an existing world or move its Nether roof.
LEGACY_TERRAIN_HEIGHT = 64
CHUNK_HEIGHT = 128
CHUNK_SIZE_Z = 16
CHUNK_VOLUME = CHUNK_SIZE_X * CHUNK_HEIGHT * CHUNK_SIZE_Z
WORLD_SEED = 73_421
DATA_BORDER = 1

# The launch option accepts every value in this safe range.  The tuple is the
# compact set a future in-game selector can expose directly.
RENDER_DISTANCE_MIN = 1
RENDER_DISTANCE_MAX = 12
RENDER_DISTANCE_OPTIONS = (2, 4, 6, 8, 10, 12)
RENDER_DISTANCE = resolve_render_distance(
    PROFILE,
    os.environ.get("VOXEL_RENDER_DISTANCE"),
)


def clamp_render_distance(value: int | float) -> int:
    """Clamp a runtime/UI value to the supported whole-chunk interval."""

    return max(RENDER_DISTANCE_MIN, min(RENDER_DISTANCE_MAX, int(round(value))))


def next_render_distance(current: int | float, step: int = 1) -> int:
    """Cycle through ``RENDER_DISTANCE_OPTIONS`` for an in-game selector."""

    direction = 1 if int(step) >= 0 else -1
    current_value = clamp_render_distance(current)
    if current_value in RENDER_DISTANCE_OPTIONS:
        index = RENDER_DISTANCE_OPTIONS.index(current_value)
    elif direction > 0:
        index = next(
            (i for i, option in enumerate(RENDER_DISTANCE_OPTIONS) if option > current_value),
            0,
        ) - 1
    else:
        index = next(
            (i for i in range(len(RENDER_DISTANCE_OPTIONS) - 1, -1, -1)
             if RENDER_DISTANCE_OPTIONS[i] < current_value),
            len(RENDER_DISTANCE_OPTIONS) - 1,
        ) + 1
    return RENDER_DISTANCE_OPTIONS[(index + direction) % len(RENDER_DISTANCE_OPTIONS)]

# Work is split across frames.  The budgets are intentionally small so chunk
# generation/meshing cannot consume an entire frame on a slow ARM core.
if PROFILE == "rpi":
    UNLOAD_DISTANCE = max(4, RENDER_DISTANCE + DATA_BORDER + 1)
    GENERATION_TIME_BUDGET = 0.00125
    MESH_TIME_BUDGET = 0.00125
    EDIT_MESH_TIME_BUDGET = 0.0025
    # Final Panda3D geometry is uploaded in bounded batches.  A typical terrain
    # chunk becomes one or two Geoms, while pathological edit patterns can no
    # longer force one giant, uninterruptible Mesh.generate() call.
    FINAL_MESH_QUADS_PER_UPLOAD = 512
    MAX_MESH_STEPS_PER_FRAME = 96
    WINDOW_SIZE = (960, 540)
    CAMERA_FOV = 85
    NOISE_OCTAVES = 3
    # Per-cell rotations stay enabled: the face-material map lets one greedy
    # rectangle contain arbitrary textures and quarter-turns.
    NATURAL_SURFACE_ROTATION = True
    HEIGHT_CACHE_SIZE = 32_768
    TREE_CACHE_SIZE = 16_384
    # The dimension-bound wild pool has one guaranteed slot for every
    # Overworld species and every Nether species.  Twenty remains small enough
    # for a Pi while avoiding a truncated cycle that could make a mob type
    # impossible to encounter.
    MOB_COUNT = 20
    VILLAGER_COUNT = 6
    MOB_SPAWNS_PER_FRAME = 2
    SHOW_DEBUG_TEXT = False
else:
    UNLOAD_DISTANCE = max(7, RENDER_DISTANCE + DATA_BORDER + 1)
    GENERATION_TIME_BUDGET = 0.0035
    MESH_TIME_BUDGET = 0.0035
    EDIT_MESH_TIME_BUDGET = 0.0060
    FINAL_MESH_QUADS_PER_UPLOAD = 2_048
    MAX_MESH_STEPS_PER_FRAME = 192
    WINDOW_SIZE = (2560, 1440)
    CAMERA_FOV = 90
    NOISE_OCTAVES = 4
    NATURAL_SURFACE_ROTATION = True
    HEIGHT_CACHE_SIZE = 131_072
    TREE_CACHE_SIZE = 65_536
    MOB_COUNT = 36
    VILLAGER_COUNT = 8
    MOB_SPAWNS_PER_FRAME = 4
    SHOW_DEBUG_TEXT = True

# A hard cap protects against a very fast generator loop monopolising a frame
# even when perf_counter() has coarse resolution on a platform.
MAX_GENERATION_STEPS_PER_FRAME = 8
# One upload step is either the material map, one packed Geom batch, or the
# final atomic commit.  Keeping this at one is what spreads the real mesh/GPU
# work across frames rather than merely time-slicing the CPU mesher.
MAX_MESH_UPLOAD_STEPS_PER_FRAME = 1
# Avoid pathological draw-call counts while retaining small upload batches for
# normal chunks.  If necessary the batch size grows to stay under this cap.
MAX_FINAL_MESH_GEOMS_PER_GROUP = 16
# Greedy mask emission is itself generator-based; this caps its longest CPU
# work unit even for a 3-D checkerboard chunk.
MAX_GREEDY_QUADS_PER_STEP = 64

# ---------------------------------------------------------------------------
# Terrain
# ---------------------------------------------------------------------------
NOISE_FREQUENCY = 0.0105
NOISE_PERSISTENCE = 0.50
NOISE_LACUNARITY = 2.0
BASE_HEIGHT = 22
TERRAIN_AMPLITUDE = 12
SAND_LEVEL = 17
DIRT_DEPTH = 4
GENERATE_BEDROCK = True

# Deterministic caves carved only through stone/deep dirt, never through the
# spawn area, surface grass layer, or bedrock.  The cave field is generated from
# the same seeded noise object, so neighbouring chunks match without sharing
# mutable state.
CAVES_ENABLED = True
CAVE_MIN_Y = 5
CAVE_SURFACE_MARGIN = 5
CAVE_SPAWN_CLEAR_RADIUS = 9
CAVE_SCALE = 0.055
CAVE_Y_SCALE = 0.115
CAVE_THRESHOLD = 0.22
CAVE_DETAIL_THRESHOLD = 0.04

TREE_CHANCE = 0.014
TREE_MIN_HEIGHT = 4
TREE_MAX_HEIGHT = 6
TREE_CANOPY_RADIUS = 2
TREE_MAX_SLOPE = 1
TREE_SPAWN_CLEAR_RADIUS = 7

# Biomes, ores and structures.  All fields are deterministic world-coordinate
# functions, so features remain seamless across chunk borders.
BIOME_SCALE = 0.0038
BIOME_DETAIL_SCALE = 0.014
DESERT_THRESHOLD = -0.34
SNOW_THRESHOLD = 0.38
FOREST_THRESHOLD = 0.10
TAIGA_HUMIDITY_THRESHOLD = -0.08
ORE_COAL_CHANCE = 0.032
ORE_IRON_CHANCE = 0.018
ORE_GOLD_CHANCE = 0.0055
ORE_DIAMOND_CHANCE = 0.0018
ORE_VEIN_RADIUS = 1
CACTUS_CHANCE = 0.010
PUMPKIN_CHANCE = 0.004

VILLAGES_ENABLED = True
VILLAGE_GRID_SIZE = 160
VILLAGE_RADIUS = 36
VILLAGE_CHANCE = 0.44
VILLAGE_MAX_SLOPE = 5
VILLAGE_STARTER_CENTER = (0, 32)
VILLAGE_PATH_HALF_WIDTH = 1
VILLAGE_HOUSE_COUNT = 7
VILLAGE_CACHE_SIZE = 4096

# Deterministic ruined portals.  The guaranteed portal is close enough to the
# starter village to be found without a long hike, while the grid settings add
# more portals in newly explored terrain without coordinating adjacent chunks.
RUINED_PORTALS_ENABLED = True
RUINED_PORTAL_STARTER_CENTER = (44, -20)
RUINED_PORTAL_GRID_SIZE = 192
RUINED_PORTAL_RADIUS = 10
RUINED_PORTAL_CHANCE = 0.34
RUINED_PORTAL_CACHE_SIZE = 2048

# The Nether reuses the compact 16x64x16 chunk format and streaming manager.
# Vanilla's lava sea is at roughly one quarter of its 128-block dimension, so
# y=15 is the proportional level here.  Independent, very-low-frequency noise
# cuts broad basins down to y=2 instead of making isolated shallow puddles.
NETHER_SEED_XOR = 0x4E4554484552
NETHER_BASE_HEIGHT = 22
NETHER_HEIGHT_VARIATION = 7
NETHER_LAVA_LEVEL = 15
NETHER_LAVA_FLOOR_MIN = 2
NETHER_LAVA_OCEAN_SCALE = 0.0065
NETHER_LAVA_OCEAN_THRESHOLD = -0.18
NETHER_LAVA_COAST_START = -0.08
NETHER_CEILING_START = 50
NETHER_PORTAL_CENTER = (0, 0)
NETHER_PORTAL_SAFE_RADIUS = 20
NETHER_FUNGUS_CHANCE = 0.018
NETHER_BASALT_COLUMN_CHANCE = 0.026

# Fortresses and bastions use the same deterministic grid/expanded-bounds
# placement contract as Overworld villages and ruined portals.  The two starter
# plans make both structure types discoverable without special demo teleports.
NETHER_STRUCTURES_ENABLED = True
NETHER_STRUCTURE_GRID_SIZE = 144
NETHER_STRUCTURE_RADIUS = 22
NETHER_STRUCTURE_CHANCE = 0.58
NETHER_STRUCTURE_CACHE_SIZE = 2048
NETHER_STRUCTURE_PORTAL_CLEAR_RADIUS = 42
NETHER_STRUCTURE_MAX_HEIGHT = 14
NETHER_FORTRESS_STARTER_CENTER = (-72, 56)
NETHER_BASTION_STARTER_CENTER = (80, -56)

# Clock fractions run from midnight to midnight, with the player waking at dawn.
DAY_NIGHT_ENABLED = True
MINECRAFT_DAY_TICKS = 24_000
DAY_LENGTH_SECONDS = 1_200.0
DAY_START_FRACTION = 0.25
ATMOSPHERE_UPDATE_INTERVAL = 0.20
OVERWORLD_SKY_COLOR = (105, 179, 216)
OVERWORLD_BIOME_SKY_COLORS = {
    "plains": OVERWORLD_SKY_COLOR,
    "forest": (105, 171, 189),
    "dark_forest": (98, 154, 171),
    "taiga": (125, 163, 191),
    "desert": (123, 191, 208),
    "badlands": (138, 179, 204),
    "snowy_plains": (142, 175, 207),
    "ocean": (85, 173, 209),
    "meadow": (113, 185, 218),
}
OVERWORLD_FOG_COLOR = (194, 221, 218)
NETHER_AMBIENT_COLOR = (227, 164, 128)
NETHER_FOG_COLORS = {
    "nether": (104, 51, 60),
    "nether_wastes": (104, 51, 60),
    "crimson_forest": (98, 35, 62),
    "warped_forest": (42, 78, 92),
    "soul_sand_valley": (46, 89, 84),
    "basalt_deltas": (78, 69, 84),
}
OVERWORLD_FOG_START_RATIO = 0.72
NETHER_FOG_START = 8.0
NETHER_FOG_END = 83.0

# ---------------------------------------------------------------------------
# Player and interaction
# ---------------------------------------------------------------------------
PLAYER_WIDTH = 0.62
PLAYER_HEIGHT = 1.80
PLAYER_EYE_HEIGHT = 1.62
PLAYER_SPEED = 5.4
PLAYER_SPRINT_MULTIPLIER = 1.60
PLAYER_MOUSE_SENSITIVITY = 40.0
GRAVITY = 24.0
# With gravity applied before movement, this clears a one-block ledge even
# at MAX_FRAME_DT (1.02 blocks), while the high-FPS limit stays below 1.21.
# A 1.5-block wall therefore requires a real intermediate stair or slab.
JUMP_SPEED = 7.6
COLLISION_EPSILON = 1e-5
COLLISION_SUBSTEP = 0.20
MAX_FRAME_DT = 0.05
BLOCK_REACH = 6.0
ACTION_COOLDOWN = 0.14
TARGET_RAYCAST_INTERVAL = 1.0 / 20.0

# ---------------------------------------------------------------------------
# Lightweight mobs
# ---------------------------------------------------------------------------
MOB_AI_INTERVAL = 0.25
MOB_PASSIVE_SPEED = 1.12
MOB_HOSTILE_SPEED = 1.55
MOB_TURN_SPEED = 190.0
MOB_MIN_SPAWN_DISTANCE = 5
MOB_MAX_SPAWN_DISTANCE = 24 if PROFILE == "desktop" else 15
MOB_MAX_STEP = 1
MOB_MAX_DROP = 2
MOB_REPOSITION_DISTANCE = (RENDER_DISTANCE + 0.75) * CHUNK_SIZE_X
MOB_WALK_PHASE_PER_BLOCK = 9.0
MOB_WALK_BLEND_SPEED = 8.0
MOB_HOSTILE_AGGRO_DISTANCE = 11.0
MOB_CONTACT_DISTANCE = 1.15
MOB_CONTACT_COOLDOWN = 1.0
MOB_BASE_SCALE = 1.0
MOB_BEHIND_SPAWN_CONE_DEGREES = 68.0
MOB_BEHIND_SPAWN_MIN_DISTANCE = 10.0

# Species-specific hostile actions.
ZOMBIE_HIT_DISTANCE = 1.30
ZOMBIE_HIT_DAMAGE = 3
ZOMBIE_HIT_COOLDOWN = 1.05
SKELETON_SHOOT_MIN_DISTANCE = 3.2
SKELETON_SHOOT_MAX_DISTANCE = 13.0
SKELETON_SHOT_COOLDOWN = 1.65
SKELETON_ARROW_SPEED = 9.5
SKELETON_ARROW_DAMAGE = 2
CREEPER_FUSE_DISTANCE = 3.15
CREEPER_CANCEL_DISTANCE = 5.2
CREEPER_FUSE_SECONDS = 1.55
CREEPER_EXPLOSION_RADIUS = 3.25
CREEPER_MAX_DAMAGE = 12

# Old names remain aliases so third-party tweaks based on the previous package
# do not crash immediately.
COW_COUNT = MOB_COUNT
COW_AI_INTERVAL = MOB_AI_INTERVAL
COW_SPEED = MOB_PASSIVE_SPEED
COW_TURN_SPEED = MOB_TURN_SPEED
COW_MIN_SPAWN_DISTANCE = MOB_MIN_SPAWN_DISTANCE
COW_MAX_SPAWN_DISTANCE = MOB_MAX_SPAWN_DISTANCE
COW_SCALE = MOB_BASE_SCALE
COW_MAX_STEP = MOB_MAX_STEP
COW_MAX_DROP = MOB_MAX_DROP
COW_REPOSITION_DISTANCE = MOB_REPOSITION_DISTANCE
COW_LEG_SWING_RADIANS = 0.48
COW_LEG_PHASE_PER_BLOCK = MOB_WALK_PHASE_PER_BLOCK
COW_LEG_BLEND_SPEED = MOB_WALK_BLEND_SPEED

# ---------------------------------------------------------------------------
# Rendering / UI / persistence
# ---------------------------------------------------------------------------
ATLAS_TILES_X = 16
ATLAS_TILES_Y = 16
ATLAS_PIXEL_SIZE = 256
ATLAS_TILE_SIZE = 16
ATLAS_HALF_TEXEL = 0.0
WATER_ALPHA = 0.68
# Show edits immediately while the affected chunks are rebuilt greedily.  The
# preview only contains the handful of voxel faces touched by an edit; it does
# not regenerate a second full chunk mesh.
DIRTY_PREVIEW_ENABLED = True
WINDOW_TITLE = f"Ursina Voxel Overhaul — {PROFILE.upper()} profile"
VSYNC = True
SHOW_SKY = True
DEBUG_UPDATE_INTERVAL = 0.50
AUTOSAVE_INTERVAL = 15.0

# Keep the original block materials and geometry at every visible distance.
# Greedy meshing already combines compatible faces while preserving each
# voxel's material in the face map.  The legacy 2x2 column approximation changes
# block identities and removes narrow builds, so it is now explicit opt-in only.
LOD_ENABLED = os.environ.get("VOXEL_COARSE_LOD", "0").strip().lower() in {
    "1", "true", "yes", "on",
}
LOD_DOWNSAMPLE = 2
LOD_START_DISTANCE = min(RENDER_DISTANCE, 2 if PROFILE == "rpi" else 3)

# Portal contact must be sustained briefly and then enters a cooldown, so the
# player cannot bounce between dimensions on consecutive frames.
PORTAL_CONTACT_SECONDS = 0.35
PORTAL_COOLDOWN_SECONDS = 2.0

MUSIC_VOLUME = 0.34

# Missing chunks are solid for collision only.  This prevents the player from
# walking into not-yet-generated data while streaming catches up.
MISSING_CHUNKS_ARE_SOLID_FOR_COLLISION = True


def validate_settings() -> None:
    """Fail early for combinations that would corrupt coordinates or arrays."""

    if min(CHUNK_SIZE_X, CHUNK_HEIGHT, CHUNK_SIZE_Z) <= 0:
        raise ValueError("Chunk dimensions must be positive")
    if DATA_BORDER < 1:
        raise ValueError("DATA_BORDER must be at least 1 for border meshing")
    if RENDER_DISTANCE < 1:
        raise ValueError("RENDER_DISTANCE must be at least 1")
    if not RENDER_DISTANCE_MIN <= RENDER_DISTANCE <= RENDER_DISTANCE_MAX:
        raise ValueError("RENDER_DISTANCE is outside the supported range")
    if any(
        distance < RENDER_DISTANCE_MIN or distance > RENDER_DISTANCE_MAX
        for distance in RENDER_DISTANCE_OPTIONS
    ):
        raise ValueError("RENDER_DISTANCE_OPTIONS contains an unsupported value")
    if UNLOAD_DISTANCE <= RENDER_DISTANCE + DATA_BORDER:
        raise ValueError("UNLOAD_DISTANCE must exceed RENDER_DISTANCE + DATA_BORDER")
    if not 0.0 < GENERATION_TIME_BUDGET < 0.1:
        raise ValueError("GENERATION_TIME_BUDGET is outside a safe range")
    if not 0.0 < MESH_TIME_BUDGET < 0.1:
        raise ValueError("MESH_TIME_BUDGET is outside a safe range")
    if not MESH_TIME_BUDGET <= EDIT_MESH_TIME_BUDGET < 0.1:
        raise ValueError("EDIT_MESH_TIME_BUDGET is outside a safe range")
    if MAX_MESH_STEPS_PER_FRAME < 1:
        raise ValueError("MAX_MESH_STEPS_PER_FRAME must be positive")
    if MAX_MESH_UPLOAD_STEPS_PER_FRAME != 1:
        raise ValueError("Exactly one final mesh upload step per frame is supported")
    if FINAL_MESH_QUADS_PER_UPLOAD < 1:
        raise ValueError("FINAL_MESH_QUADS_PER_UPLOAD must be positive")
    if MAX_FINAL_MESH_GEOMS_PER_GROUP < 1:
        raise ValueError("MAX_FINAL_MESH_GEOMS_PER_GROUP must be positive")
    if MAX_GREEDY_QUADS_PER_STEP < 1:
        raise ValueError("MAX_GREEDY_QUADS_PER_STEP must be positive")
    if NOISE_OCTAVES < 1:
        raise ValueError("NOISE_OCTAVES must be at least 1")
    if HEIGHT_CACHE_SIZE < CHUNK_SIZE_X * CHUNK_SIZE_Z:
        raise ValueError("HEIGHT_CACHE_SIZE is too small for one chunk")
    if TREE_CACHE_SIZE < CHUNK_SIZE_X * CHUNK_SIZE_Z:
        raise ValueError("TREE_CACHE_SIZE is too small for one chunk")
    if TREE_MIN_HEIGHT > TREE_MAX_HEIGHT:
        raise ValueError("TREE_MIN_HEIGHT cannot exceed TREE_MAX_HEIGHT")
    if CAVE_MIN_Y < 1 or CAVE_MIN_Y >= CHUNK_HEIGHT:
        raise ValueError("CAVE_MIN_Y must be inside the chunk")
    if CAVE_SURFACE_MARGIN < 1:
        raise ValueError("CAVE_SURFACE_MARGIN must keep caves below the surface")
    if CAVE_SCALE <= 0.0 or CAVE_Y_SCALE <= 0.0:
        raise ValueError("Cave scales must be positive")
    if ATLAS_TILES_X * ATLAS_TILE_SIZE != ATLAS_PIXEL_SIZE:
        raise ValueError("Atlas X dimensions are inconsistent")
    if ATLAS_TILES_Y * ATLAS_TILE_SIZE != ATLAS_PIXEL_SIZE:
        raise ValueError("Atlas Y dimensions are inconsistent")
    if ATLAS_TILES_X != 16 or ATLAS_TILES_Y != 16:
        raise ValueError("The expanded block registry requires a 16x16 atlas")
    if LOD_DOWNSAMPLE < 1 or CHUNK_SIZE_X % LOD_DOWNSAMPLE or CHUNK_SIZE_Z % LOD_DOWNSAMPLE:
        raise ValueError("LOD_DOWNSAMPLE must divide both horizontal chunk dimensions")
    if not 1 <= LOD_START_DISTANCE <= RENDER_DISTANCE:
        raise ValueError("LOD_START_DISTANCE must be inside the render distance")
    if not 0.0 <= OVERWORLD_FOG_START_RATIO < 1.0:
        raise ValueError("OVERWORLD_FOG_START_RATIO must be in [0, 1)")
    if not 0.0 <= NETHER_FOG_START < NETHER_FOG_END:
        raise ValueError("Nether fog distances must form a positive interval")
    if any(len(rgb) != 3 or any(channel not in range(256) for channel in rgb)
           for rgb in NETHER_FOG_COLORS.values()):
        raise ValueError("NETHER_FOG_COLORS must contain byte RGB triples")
    if any(len(rgb) != 3 or any(channel not in range(256) for channel in rgb)
           for rgb in OVERWORLD_BIOME_SKY_COLORS.values()):
        raise ValueError("OVERWORLD_BIOME_SKY_COLORS must contain byte RGB triples")
    if RUINED_PORTAL_GRID_SIZE <= RUINED_PORTAL_RADIUS * 2:
        raise ValueError("Ruined portal grid cells must leave space between structures")
    if not 1 <= NETHER_LAVA_FLOOR_MIN < NETHER_LAVA_LEVEL < NETHER_BASE_HEIGHT:
        raise ValueError("Nether lava floor, level and shelf must be strictly ordered")
    if NETHER_LAVA_OCEAN_SCALE <= 0.0:
        raise ValueError("Nether lava-ocean scale must be positive")
    if NETHER_LAVA_OCEAN_THRESHOLD >= NETHER_LAVA_COAST_START:
        raise ValueError("Nether lava-ocean threshold must be below its coast threshold")
    if NETHER_PORTAL_SAFE_RADIUS < 7:
        raise ValueError("Nether portal safe radius must contain the fixed platform")
    if not 0.0 <= NETHER_FUNGUS_CHANCE <= 1.0:
        raise ValueError("Nether fungus chance must be a probability")
    if not 0.0 <= NETHER_BASALT_COLUMN_CHANCE <= 1.0:
        raise ValueError("Nether basalt-column chance must be a probability")
    if NETHER_STRUCTURE_GRID_SIZE <= NETHER_STRUCTURE_RADIUS * 2:
        raise ValueError("Nether structure grid cells must leave space between structures")
    if not 0.0 <= NETHER_STRUCTURE_CHANCE <= 1.0:
        raise ValueError("Nether structure chance must be a probability")
    if NETHER_STRUCTURE_PORTAL_CLEAR_RADIUS <= NETHER_STRUCTURE_RADIUS:
        raise ValueError("Nether structure exclusion must protect the fixed portal")
    if NETHER_BASE_HEIGHT + NETHER_STRUCTURE_MAX_HEIGHT >= NETHER_CEILING_START:
        raise ValueError("Nether structures must fit between the shelf and ceiling")
    if NETHER_CEILING_START >= CHUNK_HEIGHT:
        raise ValueError("Nether ceiling must fit inside the chunk")
    if MOB_COUNT < 0 or VILLAGER_COUNT < 0:
        raise ValueError("Mob counts cannot be negative")
    if MOB_SPAWNS_PER_FRAME < 1:
        raise ValueError("MOB_SPAWNS_PER_FRAME must be positive")
    if VILLAGE_GRID_SIZE <= VILLAGE_RADIUS * 2:
        raise ValueError("Village grid cells must leave space between structures")
    max_surface = BASE_HEIGHT + TERRAIN_AMPLITUDE
    required_headroom = TREE_MAX_HEIGHT + TREE_CANOPY_RADIUS + 2
    if max_surface + required_headroom >= CHUNK_HEIGHT:
        raise ValueError("Terrain and trees can reach the chunk ceiling")
