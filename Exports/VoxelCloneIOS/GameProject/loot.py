"""Inventory, crafting, drops, food, and Vanilla-like mining rules.

The module intentionally has no Ursina dependency. Gameplay code can use the
same item keys for chest loot, mined blocks, recipes, food, tools, and buckets,
while tests can exercise all bookkeeping without opening a window.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Final, Iterable, Iterator, Literal, Mapping, Sequence

from block_types import (
    BED, BLACKSTONE, BLACK_WOOL, BLOCK_TYPES, BLUE_WOOL, BOOKSHELF, BRICK,
    BUILDABLE_BLOCK_IDS, CACTUS, CHEST, CLAY, COAL_ORE, COBBLESTONE, COBWEB,
    CRACKED_STONE_BRICKS, CRAFTING_TABLE, CRIMSON_PLANKS, CRIMSON_STEM,
    DARK_LEAVES, DARK_LOG, DARK_PLANKS,
    DIAMOND_BLOCK, DIAMOND_ORE, DIRT, EMERALD_BLOCK, EMERALD_ORE, FARMLAND, FURNACE,
    GILDED_BLACKSTONE,
    GLASS, GLOWSTONE, GOLD_BLOCK, GOLD_ORE, GRASS, GRAVEL, GREEN_WOOL,
    HAY_BALE, IRON_BLOCK, IRON_ORE, JACK_O_LANTERN, LAMP_BLOCK, LAVA,
    LEAVES, LOG, MOSSY_COBBLE, MOSSY_STONE_BRICKS, NETHER_BRICKS,
    NETHERRACK, NETHER_GOLD_ORE, OBSIDIAN, PACKED_MUD, PATH, PLANKS, POPPY, PUMPKIN, QUARTZ_BLOCK, RAIL, RED_WOOL,
    SAND, SANDSTONE, SANDSTONE_BRICKS, SNOW, SOUL_SAND, SPRUCE_LEAVES,
    SPRUCE_LOG, SPRUCE_PLANKS, STONE, STONE_BRICKS, TERRACOTTA, TNT,
    OAK_DOOR, SPAWNER, VILLAGE_TORCH, WARPED_PLANKS, WARPED_STEM, WATER, WITHER_SKELETON_SKULL, WOOL,
    END_STONE, END_STONE_BRICKS, PURPUR_BLOCK, PURPUR_PILLAR, PURPUR_STAIRS, PURPUR_SLAB,
    END_ROD, CHORUS_PLANT, CHORUS_FLOWER, END_PORTAL_FRAME, END_PORTAL_FRAME_EYE, SHULKER_BOX, ITEM_FRAME,
    MAGENTA_STAINED_GLASS, MAGENTA_WALL_BANNER, DRAGON_WALL_HEAD,
    base_item_block_id,
)


@dataclass(frozen=True, slots=True)
class ItemDefinition:
    display_name: str
    stack_limit: int = 64
    food_healing: int = 0
    tool_class: str = ""
    tool_tier: int = 0
    mining_speed: float = 1.0
    max_durability: int = 0
    attack_damage: float = 1.0
    armor_slot: str = ""
    armor_points: int = 0
    armor_toughness: float = 0.0
    glide_enabled: bool = False

    @property
    def damageable(self) -> bool:
        return self.max_durability > 0


ARMOR_SLOTS: Final[tuple[str, ...]] = ("head", "chest", "legs", "feet")

WOOD_DURABILITY: Final[int] = 59
STONE_DURABILITY: Final[int] = 131
IRON_DURABILITY: Final[int] = 250
DIAMOND_DURABILITY: Final[int] = 1_561


ITEM_DEFINITIONS: dict[str, ItemDefinition] = {
    "flint_and_steel": ItemDefinition("Flint and Steel", 1, max_durability=64),
    "arrow": ItemDefinition("Arrow"),
    "bow": ItemDefinition("Bow", 1, max_durability=384),
    "boat": ItemDefinition("Boat", 1),
    "flint": ItemDefinition("Flint"),
    "bread": ItemDefinition("Bread", food_healing=5),
    "apple": ItemDefinition("Apple", food_healing=4),
    "emerald": ItemDefinition("Emerald"),
    "iron_ingot": ItemDefinition("Iron Ingot"),
    "gold_ingot": ItemDefinition("Gold Ingot"),
    "gold_nugget": ItemDefinition("Gold Nugget"),
    "potato": ItemDefinition("Potato", food_healing=1),
    "wheat": ItemDefinition("Wheat"),
    "stick": ItemDefinition("Stick"),
    "coal": ItemDefinition("Coal"),
    "raw_iron": ItemDefinition("Raw Iron"),
    "raw_gold": ItemDefinition("Raw Gold"),
    "charcoal": ItemDefinition("Charcoal"),
    "cooked_beef": ItemDefinition("Steak", food_healing=8),
    "cooked_porkchop": ItemDefinition("Cooked Porkchop", food_healing=8),
    "cooked_mutton": ItemDefinition("Cooked Mutton", food_healing=6),
    "cooked_chicken": ItemDefinition("Cooked Chicken", food_healing=6),
    "baked_potato": ItemDefinition("Baked Potato", food_healing=5),
    "green_dye": ItemDefinition("Green Dye"),
    "nether_brick": ItemDefinition("Nether Brick"),
    "iron_nugget": ItemDefinition("Iron Nugget"),
    "diamond": ItemDefinition("Diamond"),
    "empty_bucket": ItemDefinition("Bucket", 16),
    "water_bucket": ItemDefinition("Water Bucket", 1),
    "lava_bucket": ItemDefinition("Lava Bucket", 1),
    "milk_bucket": ItemDefinition("Milk Bucket", 1),
    # Mob drops.  They use stable, asset-compatible Minecraft item keys so the
    # rendering and trading layers can share this registry without adapters.
    "leather": ItemDefinition("Leather"),
    "raw_beef": ItemDefinition("Raw Beef", food_healing=2),
    "raw_porkchop": ItemDefinition("Raw Porkchop", food_healing=2),
    "raw_mutton": ItemDefinition("Raw Mutton", food_healing=2),
    "raw_chicken": ItemDefinition("Raw Chicken", food_healing=1),
    "feather": ItemDefinition("Feather"),
    "egg": ItemDefinition("Egg", 16),
    "bone": ItemDefinition("Bone"),
    "rotten_flesh": ItemDefinition("Rotten Flesh", food_healing=1),
    "gunpowder": ItemDefinition("Gunpowder"),
    "string": ItemDefinition("String"),
    "spider_eye": ItemDefinition("Spider Eye", food_healing=2),
    "ender_pearl": ItemDefinition("Ender Pearl", 16),
    "ender_eye": ItemDefinition("Eye of Ender"),
    "shulker_shell": ItemDefinition("Shulker Shell"),
    "elytra": ItemDefinition("Elytra", 1, max_durability=432, armor_slot="chest", glide_enabled=True),
    "chorus_fruit": ItemDefinition("Chorus Fruit", food_healing=4),
    "popped_chorus_fruit": ItemDefinition("Popped Chorus Fruit"),
    "blaze_rod": ItemDefinition("Blaze Rod"),
    "blaze_powder": ItemDefinition("Blaze Powder"),
    "magma_cream": ItemDefinition("Magma Cream"),
    "wither_skeleton_skull": ItemDefinition("Wither Skeleton Skull"),
    "nether_star": ItemDefinition("Nether Star"),
    "poppy": ItemDefinition("Poppy"),
    # Small shared trade/crafting vocabulary used by villagers.
    "paper": ItemDefinition("Paper"),
    "book": ItemDefinition("Book"),
    "carrot": ItemDefinition("Carrot", food_healing=2),
    # Tools and weapons.  Damage is stored on each ItemStack instance rather
    # than globally, so two tools of the same kind can wear independently.
    "wooden_pickaxe": ItemDefinition("Wooden Pickaxe", 1, tool_class="pickaxe", tool_tier=1, mining_speed=2.0, max_durability=WOOD_DURABILITY, attack_damage=2.0),
    "stone_pickaxe": ItemDefinition("Stone Pickaxe", 1, tool_class="pickaxe", tool_tier=2, mining_speed=4.0, max_durability=STONE_DURABILITY, attack_damage=3.0),
    "iron_pickaxe": ItemDefinition("Iron Pickaxe", 1, tool_class="pickaxe", tool_tier=3, mining_speed=6.0, max_durability=IRON_DURABILITY, attack_damage=4.0),
    "diamond_pickaxe": ItemDefinition("Diamond Pickaxe", 1, tool_class="pickaxe", tool_tier=4, mining_speed=8.0, max_durability=DIAMOND_DURABILITY, attack_damage=5.0),
    "wooden_axe": ItemDefinition("Wooden Axe", 1, tool_class="axe", tool_tier=1, mining_speed=2.0, max_durability=WOOD_DURABILITY, attack_damage=7.0),
    "stone_axe": ItemDefinition("Stone Axe", 1, tool_class="axe", tool_tier=2, mining_speed=4.0, max_durability=STONE_DURABILITY, attack_damage=9.0),
    "iron_axe": ItemDefinition("Iron Axe", 1, tool_class="axe", tool_tier=3, mining_speed=6.0, max_durability=IRON_DURABILITY, attack_damage=9.0),
    "diamond_axe": ItemDefinition("Diamond Axe", 1, tool_class="axe", tool_tier=4, mining_speed=8.0, max_durability=DIAMOND_DURABILITY, attack_damage=9.0),
    "wooden_shovel": ItemDefinition("Wooden Shovel", 1, tool_class="shovel", tool_tier=1, mining_speed=2.0, max_durability=WOOD_DURABILITY, attack_damage=2.5),
    "stone_shovel": ItemDefinition("Stone Shovel", 1, tool_class="shovel", tool_tier=2, mining_speed=4.0, max_durability=STONE_DURABILITY, attack_damage=3.5),
    "iron_shovel": ItemDefinition("Iron Shovel", 1, tool_class="shovel", tool_tier=3, mining_speed=6.0, max_durability=IRON_DURABILITY, attack_damage=4.5),
    "diamond_shovel": ItemDefinition("Diamond Shovel", 1, tool_class="shovel", tool_tier=4, mining_speed=8.0, max_durability=DIAMOND_DURABILITY, attack_damage=5.5),
    "wooden_hoe": ItemDefinition("Wooden Hoe", 1, tool_class="hoe", tool_tier=1, mining_speed=2.0, max_durability=WOOD_DURABILITY),
    "stone_hoe": ItemDefinition("Stone Hoe", 1, tool_class="hoe", tool_tier=2, mining_speed=4.0, max_durability=STONE_DURABILITY),
    "iron_hoe": ItemDefinition("Iron Hoe", 1, tool_class="hoe", tool_tier=3, mining_speed=6.0, max_durability=IRON_DURABILITY),
    "diamond_hoe": ItemDefinition("Diamond Hoe", 1, tool_class="hoe", tool_tier=4, mining_speed=8.0, max_durability=DIAMOND_DURABILITY),
    "shears": ItemDefinition("Shears", 1, tool_class="shears", tool_tier=3, mining_speed=1.0, max_durability=238),
    "wooden_sword": ItemDefinition("Wooden Sword", 1, tool_class="sword", tool_tier=1, max_durability=WOOD_DURABILITY, attack_damage=4.0),
    "stone_sword": ItemDefinition("Stone Sword", 1, tool_class="sword", tool_tier=2, max_durability=STONE_DURABILITY, attack_damage=5.0),
    "iron_sword": ItemDefinition("Iron Sword", 1, tool_class="sword", tool_tier=3, max_durability=IRON_DURABILITY, attack_damage=6.0),
    "diamond_sword": ItemDefinition("Diamond Sword", 1, tool_class="sword", tool_tier=4, max_durability=DIAMOND_DURABILITY, attack_damage=7.0),
}


def _register_armor_set(
    prefix: str,
    display_material: str,
    durability: tuple[int, int, int, int],
    protection: tuple[int, int, int, int],
    *,
    toughness: float = 0.0,
) -> None:
    names = ("helmet", "chestplate", "leggings", "boots")
    for slot, name, maximum, points in zip(
        ARMOR_SLOTS, names, durability, protection
    ):
        key = f"{prefix}_{name}"
        ITEM_DEFINITIONS[key] = ItemDefinition(
            f"{display_material} {name.title()}",
            1,
            max_durability=maximum,
            armor_slot=slot,
            armor_points=points,
            armor_toughness=toughness,
        )


_register_armor_set("leather", "Leather", (55, 80, 75, 65), (1, 3, 2, 1))
_register_armor_set("golden", "Golden", (77, 112, 105, 91), (2, 5, 3, 1))
_register_armor_set("chainmail", "Chainmail", (165, 240, 225, 195), (2, 5, 4, 1))
_register_armor_set("iron", "Iron", (165, 240, 225, 195), (2, 6, 5, 2))
_register_armor_set(
    "diamond", "Diamond", (363, 528, 495, 429), (3, 8, 6, 3), toughness=2.0
)


def block_item_key(block_id: int) -> str:
    """Return the stable inventory key for a placeable block."""

    value = int(block_id)
    if value not in BLOCK_TYPES or value not in BUILDABLE_BLOCK_IDS:
        raise ValueError(f"Block {value} is not a placeable inventory item")
    return f"block:{value}"


def block_id_from_item(item: str) -> int | None:
    text = str(item)
    if text == "wither_skeleton_skull":
        return WITHER_SKELETON_SKULL
    if text == "poppy":
        return POPPY
    if not text.startswith("block:"):
        return None
    try:
        block_id = int(text.partition(":")[2])
    except ValueError:
        return None
    return block_id if block_id in BUILDABLE_BLOCK_IDS else None


for _block_id in BUILDABLE_BLOCK_IDS:
    ITEM_DEFINITIONS[block_item_key(_block_id)] = ItemDefinition(
        BLOCK_TYPES[_block_id].name, 1 if _block_id == SHULKER_BOX else 64
    )

ITEM_DISPLAY_NAMES: dict[str, str] = {
    key: definition.display_name for key, definition in ITEM_DEFINITIONS.items()
}


def item_display_name(item: str) -> str:
    try:
        return ITEM_DEFINITIONS[str(item)].display_name
    except KeyError as exc:
        raise ValueError(f"Unknown item: {item}") from exc


def item_stack_limit(item: str) -> int:
    try:
        return ITEM_DEFINITIONS[str(item)].stack_limit
    except KeyError as exc:
        raise ValueError(f"Unknown item: {item}") from exc


def placement_item_key(block_id: int) -> str:
    """Map hotbar fluids to their filled buckets and normal blocks to stacks."""

    value = int(block_id)
    if value == WATER:
        return "water_bucket"
    if value == LAVA:
        return "lava_bucket"
    if value == POPPY:
        return "poppy"
    return block_item_key(value)


SHULKER_BOX_ITEM: Final[str] = block_item_key(SHULKER_BOX)
SHULKER_SLOT_COUNT: Final[int] = 27


@dataclass(frozen=True, slots=True)
class ItemStack:
    item: str
    count: int = 1
    damage: int = 0
    contents: tuple["ItemStack | None", ...] | None = None

    def __post_init__(self) -> None:
        key = str(self.item)
        amount = int(self.count)
        wear = int(self.damage)
        if key not in ITEM_DEFINITIONS:
            raise ValueError(f"Unknown item: {key}")
        if amount <= 0:
            raise ValueError("Item stack count must be positive")
        definition = ITEM_DEFINITIONS[key]
        if wear < 0:
            raise ValueError("Item damage must not be negative")
        if definition.max_durability <= 0 and wear:
            raise ValueError(f"{key} is not damageable")
        if definition.max_durability > 0 and wear >= definition.max_durability:
            raise ValueError("Broken items cannot remain in an inventory stack")
        if definition.max_durability > 0 and wear and amount != 1:
            raise ValueError("Damaged items cannot represent multiple instances")
        object.__setattr__(self, "item", key)
        object.__setattr__(self, "count", amount)
        object.__setattr__(self, "damage", wear)
        if self.contents is not None:
            if key != SHULKER_BOX_ITEM or amount != 1:
                raise ValueError("Only one shulker box may carry container contents")
            if not isinstance(self.contents, (list, tuple)) or len(self.contents) != SHULKER_SLOT_COUNT:
                raise ValueError("Shulker box contents require exactly 27 slots")
            values = []
            for child in self.contents:
                if child is None:
                    values.append(None)
                    continue
                child_key = child.get("item") if isinstance(child, Mapping) else getattr(child, "item", None)
                if child_key == SHULKER_BOX_ITEM:
                    raise ValueError("Shulker boxes cannot contain other shulker boxes")
                parsed = item_stack_from_record(child)
                if parsed.count > item_stack_limit(parsed.item):
                    raise ValueError("Shulker contents exceed the item slot limit")
                values.append(parsed)
            object.__setattr__(self, "contents", tuple(values))

    @property
    def display_name(self) -> str:
        return item_display_name(self.item)

    @property
    def definition(self) -> ItemDefinition:
        return ITEM_DEFINITIONS[self.item]

    @property
    def max_durability(self) -> int:
        return self.definition.max_durability

    @property
    def remaining_durability(self) -> int:
        maximum = self.max_durability
        return max(0, maximum - self.damage) if maximum else 0

    @property
    def durability_fraction(self) -> float:
        maximum = self.max_durability
        return self.remaining_durability / maximum if maximum else 1.0

    @property
    def damageable(self) -> bool:
        return self.max_durability > 0

    def with_count(self, count: int) -> "ItemStack":
        return ItemStack(self.item, int(count), self.damage, self.contents)

    def with_damage(self, damage: int) -> "ItemStack":
        return ItemStack(self.item, self.count, int(damage), self.contents)


def item_stack_from_record(value: object) -> ItemStack:
    """Restore an inventory, drop or container stack including portable contents."""
    if isinstance(value, ItemStack):
        return value
    if isinstance(value, Mapping):
        if not {"item"}.issubset(value) or not set(value).issubset({"slot", "item", "count", "damage", "contents"}):
            raise ValueError("Item stack record contains unexpected fields")
        item, count, damage = value["item"], value.get("count", 1), value.get("damage", 0)
        contents = value.get("contents")
    else:
        try:
            item, count, damage = value.item, value.count, value.damage
        except AttributeError as exc:
            raise ValueError("Invalid item stack record") from exc
        contents = getattr(value, "contents", None)
    if not isinstance(item, str) or isinstance(count, bool) or not isinstance(count, int) or isinstance(damage, bool) or not isinstance(damage, int):
        raise ValueError("Item stack needs a string key and integer count/damage")
    return ItemStack(item, count, damage, contents)


def item_stack_record(stack: ItemStack) -> dict[str, object]:
    """Return a detached JSON-compatible record; old stacks keep their exact shape."""
    value = item_stack_from_record(stack)
    result = {"item": value.item, "count": value.count, "damage": value.damage}
    if value.contents is not None:
        result["contents"] = [None if child is None else item_stack_record(child) for child in value.contents]
    return result


@dataclass(frozen=True, slots=True)
class RecipeIngredient:
    """A count of one item or a Minecraft-like interchangeable item tag."""

    items: tuple[str, ...]
    count: int
    label: str = ""

    def __post_init__(self) -> None:
        options = tuple(str(item) for item in self.items)
        if not options or any(item not in ITEM_DEFINITIONS for item in options):
            raise ValueError("Recipe ingredient contains an unknown item")
        amount = int(self.count)
        if amount <= 0:
            raise ValueError("Recipe ingredient count must be positive")
        object.__setattr__(self, "items", options)
        object.__setattr__(self, "count", amount)

    @property
    def display_name(self) -> str:
        return self.label or item_display_name(self.items[0])


@dataclass(frozen=True, slots=True)
class CraftingRecipe:
    key: str
    display_name: str
    ingredients: tuple[RecipeIngredient, ...]
    output: ItemStack
    requires_table: bool = False
    requires_furnace: bool = False
    pattern: tuple[tuple[tuple[str, ...] | None, ...], ...] = ()
    allow_mirror: bool = True
    requires_damaged_inputs: bool = False

    @property
    def width(self) -> int:
        return len(self.pattern[0]) if self.pattern else 0

    @property
    def height(self) -> int:
        return len(self.pattern)


_PLANK_ITEMS: Final[tuple[str, ...]] = tuple(
    block_item_key(block_id)
    for block_id in (PLANKS, SPRUCE_PLANKS, DARK_PLANKS, WARPED_PLANKS, CRIMSON_PLANKS)
)


def _one(item: str, count: int, label: str = "") -> RecipeIngredient:
    return RecipeIngredient((item,), count, label)


def _planks(count: int) -> RecipeIngredient:
    return RecipeIngredient(_PLANK_ITEMS, count, "Planks")


RecipeCell = tuple[str, ...] | None
RecipePattern = tuple[tuple[RecipeCell, ...], ...]


def _cell(item: str) -> tuple[str, ...]:
    if item not in ITEM_DEFINITIONS:
        raise ValueError(f"Unknown recipe item: {item}")
    return (item,)


def _pattern(*rows: Sequence[RecipeCell]) -> RecipePattern:
    normalized = tuple(tuple(cell for cell in row) for row in rows)
    if not normalized or not normalized[0]:
        raise ValueError("Crafting patterns must not be empty")
    width = len(normalized[0])
    if len(normalized) > 3 or width > 3 or any(len(row) != width for row in normalized):
        raise ValueError("Crafting patterns must be rectangular and at most 3x3")
    for row in normalized:
        for cell in row:
            if cell is not None and (
                not cell or any(item not in ITEM_DEFINITIONS for item in cell)
            ):
                raise ValueError("Crafting pattern contains an unknown item")
    return normalized


def _ingredients_from_pattern(pattern: RecipePattern) -> tuple[RecipeIngredient, ...]:
    counts: dict[tuple[str, ...], int] = {}
    order: list[tuple[str, ...]] = []
    for row in pattern:
        for cell in row:
            if cell is None:
                continue
            choices = tuple(cell)
            if choices not in counts:
                order.append(choices)
                counts[choices] = 0
            counts[choices] += 1
    return tuple(
        RecipeIngredient(
            choices,
            counts[choices],
            "Planks" if choices == _PLANK_ITEMS else "",
        )
        for choices in order
    )


def _shaped(
    key: str,
    display_name: str,
    pattern: RecipePattern,
    output: ItemStack,
    *,
    requires_table: bool | None = None,
    allow_mirror: bool = True,
) -> CraftingRecipe:
    table = (
        pattern and (len(pattern) > 2 or len(pattern[0]) > 2)
        if requires_table is None
        else bool(requires_table)
    )
    return CraftingRecipe(
        key,
        display_name,
        _ingredients_from_pattern(pattern),
        output,
        requires_table=bool(table),
        pattern=pattern,
        allow_mirror=allow_mirror,
    )


_P: Final[tuple[str, ...]] = _PLANK_ITEMS
_S: Final[tuple[str, ...]] = _cell("stick")
_C: Final[tuple[str, ...]] = _cell(block_item_key(COBBLESTONE))
_I: Final[tuple[str, ...]] = _cell("iron_ingot")
_D: Final[tuple[str, ...]] = _cell("diamond")
_G: Final[tuple[str, ...]] = _cell("gold_ingot")
_L: Final[tuple[str, ...]] = _cell("leather")

_recipes: list[CraftingRecipe] = [
    CraftingRecipe("ender_eye", "Eye of Ender", (RecipeIngredient(("ender_pearl",), 1), RecipeIngredient(("blaze_powder",), 1)), ItemStack("ender_eye")),
    CraftingRecipe("flint_and_steel", "Flint and Steel", (RecipeIngredient(("iron_ingot",), 1), RecipeIngredient(("flint",), 1)), ItemStack("flint_and_steel")),
    _shaped("oak_planks", "Oak Planks x4", _pattern((_cell(block_item_key(LOG)),)), ItemStack(block_item_key(PLANKS), 4)),
    _shaped("spruce_planks", "Spruce Planks x4", _pattern((_cell(block_item_key(SPRUCE_LOG)),)), ItemStack(block_item_key(SPRUCE_PLANKS), 4)),
    _shaped("dark_planks", "Dark Oak Planks x4", _pattern((_cell(block_item_key(DARK_LOG)),)), ItemStack(block_item_key(DARK_PLANKS), 4)),
    _shaped("warped_planks", "Warped Planks x4", _pattern((_cell(block_item_key(WARPED_STEM)),)), ItemStack(block_item_key(WARPED_PLANKS), 4)),
    _shaped("crimson_planks", "Crimson Planks x4", _pattern((_cell(block_item_key(CRIMSON_STEM)),)), ItemStack(block_item_key(CRIMSON_PLANKS), 4)),
    _shaped("sticks", "Sticks x4", _pattern((_P,), (_P,)), ItemStack("stick", 4)),
    _shaped("crafting_table", "Crafting Table", _pattern((_P, _P), (_P, _P)), ItemStack(block_item_key(CRAFTING_TABLE))),
    _shaped("chest", "Chest", _pattern((_P, _P, _P), (_P, None, _P), (_P, _P, _P)), ItemStack(block_item_key(CHEST))),
    _shaped("bread", "Bread", _pattern((_cell("wheat"), _cell("wheat"), _cell("wheat"))), ItemStack("bread")),
    _shaped("furnace", "Furnace", _pattern((_C, _C, _C), (_C, None, _C), (_C, _C, _C)), ItemStack(block_item_key(FURNACE))),
    _shaped("bucket", "Bucket", _pattern((_I, None, _I), (None, _I, None)), ItemStack("empty_bucket")),
    _shaped("shears", "Shears", _pattern((None, _I), (_I, None)), ItemStack("shears")),
    _shaped(
        "bow", "Bow",
        _pattern((None, _S, _cell("string")),
                 (_S, None, _cell("string")),
                 (None, _S, _cell("string"))),
        ItemStack("bow"),
    ),
    _shaped(
        "arrows", "Arrows x4",
        _pattern((_cell("flint"),), (_S,), (_cell("feather"),)),
        ItemStack("arrow", 4),
    ),
    _shaped(
        "bed", "Red Bed",
        _pattern(
            (_cell(block_item_key(WOOL)),) * 3,
            (_P, _P, _P),
        ),
        ItemStack(block_item_key(BED)),
    ),
    _shaped(
        "oak_door", "Oak Door x3",
        _pattern((_P, _P), (_P, _P), (_P, _P)),
        ItemStack(block_item_key(OAK_DOOR), 3),
    ),
    _shaped(
        "tnt", "TNT",
        _pattern(
            (_cell("gunpowder"), _cell(block_item_key(SAND)), _cell("gunpowder")),
            (_cell(block_item_key(SAND)), _cell("gunpowder"), _cell(block_item_key(SAND))),
            (_cell("gunpowder"), _cell(block_item_key(SAND)), _cell("gunpowder")),
        ),
        ItemStack(block_item_key(TNT)),
    ),
]


def _append_storage_recipes() -> None:
    """Keep all existing reversible storage blocks lossless in both grids."""

    for block_id, item, name in (
        (IRON_BLOCK, "iron_ingot", "Iron"),
        (GOLD_BLOCK, "gold_ingot", "Gold"),
        (DIAMOND_BLOCK, "diamond", "Diamond"),
        (EMERALD_BLOCK, "emerald", "Emerald"),
        (HAY_BALE, "wheat", "Hay Bale"),
    ):
        key = name.lower().replace(" ", "_")
        cell = _cell(item)
        _recipes.append(_shaped(
            f"compress_{key}", BLOCK_TYPES[block_id].name,
            _pattern((cell,) * 3, (cell,) * 3, (cell,) * 3),
            ItemStack(block_item_key(block_id)),
        ))
        _recipes.append(_shaped(
            f"unpack_{key}", f"{item_display_name(item)} x9",
            _pattern((_cell(block_item_key(block_id)),)),
            ItemStack(item, 9),
        ))
    nugget = _cell("gold_nugget")
    _recipes.extend((
        _shaped("gold_nuggets", "Gold Nuggets x9", _pattern((_G,)), ItemStack("gold_nugget", 9)),
        _shaped("gold_ingot", "Gold Ingot", _pattern((nugget,) * 3, (nugget,) * 3, (nugget,) * 3), ItemStack("gold_ingot")),
    ))


_append_storage_recipes()


def _append_tool_recipes(prefix: str, material: tuple[str, ...]) -> None:
    display = " ".join(part.title() for part in prefix.split("_"))
    _recipes.extend(
        (
            _shaped(
                f"{prefix}_pickaxe", f"{display} Pickaxe",
                _pattern((material, material, material), (None, _S, None), (None, _S, None)),
                ItemStack(f"{prefix}_pickaxe"),
            ),
            _shaped(
                f"{prefix}_axe", f"{display} Axe",
                _pattern((material, material), (material, _S), (None, _S)),
                ItemStack(f"{prefix}_axe"),
            ),
            _shaped(
                f"{prefix}_shovel", f"{display} Shovel",
                _pattern((material,), (_S,), (_S,)),
                ItemStack(f"{prefix}_shovel"),
            ),
            _shaped(
                f"{prefix}_hoe", f"{display} Hoe",
                _pattern((material, material), (None, _S), (None, _S)),
                ItemStack(f"{prefix}_hoe"),
            ),
            _shaped(
                f"{prefix}_sword", f"{display} Sword",
                _pattern((material,), (material,), (_S,)),
                ItemStack(f"{prefix}_sword"),
            ),
        )
    )


for _tool_prefix, _tool_material in (
    ("wooden", _P),
    ("stone", _C),
    ("iron", _I),
    ("diamond", _D),
):
    _append_tool_recipes(_tool_prefix, _tool_material)


def _append_armor_recipes(prefix: str, material: tuple[str, ...]) -> None:
    display = " ".join(part.title() for part in prefix.split("_"))
    _recipes.extend(
        (
            _shaped(
                f"{prefix}_helmet", f"{display} Helmet",
                _pattern((material, material, material), (material, None, material)),
                ItemStack(f"{prefix}_helmet"),
            ),
            _shaped(
                f"{prefix}_chestplate", f"{display} Chestplate",
                _pattern((material, None, material), (material, material, material), (material, material, material)),
                ItemStack(f"{prefix}_chestplate"),
            ),
            _shaped(
                f"{prefix}_leggings", f"{display} Leggings",
                _pattern((material, material, material), (material, None, material), (material, None, material)),
                ItemStack(f"{prefix}_leggings"),
            ),
            _shaped(
                f"{prefix}_boots", f"{display} Boots",
                _pattern((material, None, material), (material, None, material)),
                ItemStack(f"{prefix}_boots"),
            ),
        )
    )


for _armor_prefix, _armor_material in (
    ("leather", _L),
    ("golden", _G),
    ("iron", _I),
    ("diamond", _D),
):
    _append_armor_recipes(_armor_prefix, _armor_material)

# End progression and native building materials.
_end_stone = _cell(block_item_key(END_STONE))
_purpur = _cell(block_item_key(PURPUR_BLOCK))
_purpur_slab = _cell(block_item_key(PURPUR_SLAB))
_popped = _cell("popped_chorus_fruit")
_recipes.extend((
    _shaped("shulker_box", "Shulker Box", _pattern((_cell("shulker_shell"),), (_cell(block_item_key(CHEST)),), (_cell("shulker_shell"),)), ItemStack(SHULKER_BOX_ITEM)),
    _shaped("item_frame", "Item Frame", _pattern((_S, _S, _S), (_S, _L, _S), (_S, _S, _S)), ItemStack(block_item_key(ITEM_FRAME))),
    _shaped("end_stone_bricks", "End Stone Bricks x4", _pattern((_end_stone, _end_stone), (_end_stone, _end_stone)), ItemStack(block_item_key(END_STONE_BRICKS), 4)),
    _shaped("purpur_block", "Purpur Block x4", _pattern((_popped, _popped), (_popped, _popped)), ItemStack(block_item_key(PURPUR_BLOCK), 4)),
    _shaped("purpur_slab", "Purpur Slab x6", _pattern((_purpur, _purpur, _purpur)), ItemStack(block_item_key(PURPUR_SLAB), 6)),
    _shaped("purpur_pillar", "Purpur Pillar x2", _pattern((_purpur_slab,), (_purpur_slab,)), ItemStack(block_item_key(PURPUR_PILLAR), 2)),
    _shaped("purpur_stairs", "Purpur Stairs x4", _pattern((_purpur, None, None), (_purpur, _purpur, None), (_purpur, _purpur, _purpur)), ItemStack(block_item_key(PURPUR_STAIRS), 4)),
    _shaped("end_rod", "End Rod x4", _pattern((_cell("blaze_rod"),), (_popped,)), ItemStack(block_item_key(END_ROD), 4)),
))

# ingredient describes the old one-shot crafting API; live furnaces use their
# These inputs and outputs are drawn from the installed vanilla recipe data.
# Keep stable recipe keys for inventory/session compatibility. The furnace has
# independent timed fuel storage and derives its recipe from the upper slot.
_FURNACE_INPUT_GROUPS = (
    ("chorus_fruit", ("chorus_fruit",), "popped_chorus_fruit"),
    ("iron", ("raw_iron", block_item_key(IRON_ORE)), "iron_ingot"),
    ("gold", ("raw_gold", block_item_key(GOLD_ORE), block_item_key(NETHER_GOLD_ORE)), "gold_ingot"),
    ("coal", (block_item_key(COAL_ORE),), "coal"),
    ("diamond", (block_item_key(DIAMOND_ORE),), "diamond"),
    ("stone", (block_item_key(COBBLESTONE),), block_item_key(STONE)),
    ("glass", (block_item_key(SAND),), block_item_key(GLASS)),
    ("terracotta", (block_item_key(CLAY),), block_item_key(TERRACOTTA)),
    ("cracked_stone_bricks", (block_item_key(STONE_BRICKS),), block_item_key(CRACKED_STONE_BRICKS)),
    ("charcoal", tuple(block_item_key(value) for value in (LOG, SPRUCE_LOG, DARK_LOG)), "charcoal"),
    ("beef", ("raw_beef",), "cooked_beef"),
    ("porkchop", ("raw_porkchop",), "cooked_porkchop"),
    ("mutton", ("raw_mutton",), "cooked_mutton"),
    ("chicken", ("raw_chicken",), "cooked_chicken"),
    ("potato", ("potato",), "baked_potato"),
    ("green_dye", (block_item_key(CACTUS),), "green_dye"),
    ("nether_brick", (block_item_key(NETHERRACK),), "nether_brick"),
    ("iron_salvage", tuple(item for item, definition in ITEM_DEFINITIONS.items()
                           if item.startswith(("iron_", "chainmail_"))
                           and definition.damageable), "iron_nugget"),
    ("gold_salvage", tuple(item for item, definition in ITEM_DEFINITIONS.items()
                           if item.startswith("golden_") and definition.damageable), "gold_nugget"),
)
_recipes.extend(
    CraftingRecipe(
        f"smelt_{key}", f"Smelt {item_display_name(output)}",
        (RecipeIngredient(inputs, 1), _one("coal", 1)),
        ItemStack(output), requires_furnace=True,
    )
    for key, inputs, output in _FURNACE_INPUT_GROUPS
)

_recipes.append(_shaped(
    "torches", "Torches x4",
    _pattern((("coal", "charcoal"),), (_S,)),
    ItemStack(block_item_key(VILLAGE_TORCH), 4),
))

# Two worn tools make one fully repaired tool.  This intentionally restores
# full durability, independent of the remaining durability of either input.
# Keep these after existing recipes so their stable catalog order is retained.
_recipes.extend(
    CraftingRecipe(
        f"repair_{item}", f"Repair {definition.display_name}",
        (_one(item, 2, f"Damaged {definition.display_name}"),),
        ItemStack(item), requires_damaged_inputs=True,
    )
    for item, definition in ITEM_DEFINITIONS.items()
    if definition.damageable and not definition.armor_slot
    and (definition.tool_class or item in {"bow", "flint_and_steel"})
)

# Append new recipes to preserve the catalog indices stored by older sessions.
# A rod yields two powder, so twelve portal eyes need six rods and twelve pearls.
_recipes.extend((
    CraftingRecipe(
        "blaze_powder", "Blaze Powder x2",
        (_one("blaze_rod", 1),), ItemStack("blaze_powder", 2),
    ),
    _shaped(
        "boat", "Boat",
        _pattern((_P, None, _P), (_P, _P, _P)),
        ItemStack("boat"),
    ),
))

CRAFTING_RECIPES: Final[tuple[CraftingRecipe, ...]] = tuple(_recipes)
RECIPES_BY_KEY: Final[dict[str, CraftingRecipe]] = {
    recipe.key: recipe for recipe in CRAFTING_RECIPES
}


def furnace_recipe_for_input(item: str) -> CraftingRecipe | None:
    """Resolve a furnace recipe from its input, without a recipe selection."""

    return next((
        recipe for recipe in CRAFTING_RECIPES
        if recipe.requires_furnace and item in recipe.ingredients[0].items
    ), None)


def furnace_fuel_seconds(item: str) -> float:
    """Vanilla burn durations for the fuel items supported by this game."""

    direct = {"coal": 80.0, "charcoal": 80.0, "lava_bucket": 1000.0,
              "blaze_rod": 120.0, "stick": 5.0, "bow": 15.0}
    if item in direct:
        return direct[item]
    if item.startswith("wooden_") and item in ITEM_DEFINITIONS:
        return 10.0
    block = block_id_from_item(item)
    if block in {LOG, SPRUCE_LOG, DARK_LOG, PLANKS, SPRUCE_PLANKS,
                 DARK_PLANKS, CHEST, CRAFTING_TABLE, BOOKSHELF}:
        return 15.0
    if block in {WOOL, RED_WOOL, BLUE_WOOL, GREEN_WOOL, BLACK_WOOL}:
        return 5.0
    if block == OAK_DOOR:
        return 10.0
    return 0.0


def furnace_fuel_remainder(item: str) -> ItemStack | None:
    return ItemStack("empty_bucket") if item == "lava_bucket" else None


@dataclass(frozen=True, slots=True)
class RecipeMatch:
    recipe: CraftingRecipe
    consumed_slots: tuple[int, ...]
    offset: tuple[int, int]
    mirrored: bool = False


@dataclass(frozen=True, slots=True)
class GridCraftResult:
    slots: tuple[ItemStack | None, ...]
    output: ItemStack
    match: RecipeMatch


def _grid_item(value: ItemStack | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, ItemStack):
        return value.item
    item = str(value)
    if item not in ITEM_DEFINITIONS:
        raise ValueError(f"Unknown crafting-grid item: {item}")
    return item


def _pattern_orientations(
    recipe: CraftingRecipe,
) -> tuple[tuple[RecipePattern, bool], ...]:
    if not recipe.pattern:
        return ()
    normal = recipe.pattern
    mirrored = tuple(tuple(reversed(row)) for row in normal)
    if not recipe.allow_mirror or mirrored == normal:
        return ((normal, False),)
    return ((normal, False), (mirrored, True))


def match_crafting_recipe(
    grid: Sequence[ItemStack | str | None],
    width: int,
    height: int,
    *,
    table: bool = False,
    recipes: Sequence[CraftingRecipe] = CRAFTING_RECIPES,
) -> RecipeMatch | None:
    """Match exact shaped or shapeless ingredients in a 2x2/3x3 crafting grid.

    Empty cells outside a shifted recipe pattern must stay empty.  Horizontal
    mirroring is supported where the recipe permits it; rotations are never
    accepted.  Furnace recipes intentionally use the existing station API and
    are not considered crafting-grid recipes.
    """

    grid_width = int(width)
    grid_height = int(height)
    if not 1 <= grid_width <= 3 or not 1 <= grid_height <= 3:
        raise ValueError("Crafting grids must be between 1x1 and 3x3")
    if len(grid) != grid_width * grid_height:
        raise ValueError("Crafting-grid length does not match its dimensions")
    items = tuple(_grid_item(value) for value in grid)

    for recipe in recipes:
        if recipe.requires_furnace:
            continue
        if recipe.requires_table and not table:
            continue
        if not recipe.pattern:
            occupied = tuple(index for index, item in enumerate(items) if item is not None)
            units = tuple(ingredient.items for ingredient in recipe.ingredients for _ in range(ingredient.count))
            if len(occupied) != len(units):
                continue
            if recipe.requires_damaged_inputs and any(
                not isinstance(grid[index], ItemStack)
                or grid[index].count != 1 or grid[index].damage <= 0
                for index in occupied
            ):
                continue
            def assign_unit(unit: int, available: tuple[int, ...]) -> bool:
                if unit == len(units):
                    return True
                return any(items[index] in units[unit] and assign_unit(unit + 1, tuple(other for other in available if other != index)) for index in available)
            if assign_unit(0, occupied):
                return RecipeMatch(recipe, occupied, (0, 0), False)
            continue
        for pattern, mirrored in _pattern_orientations(recipe):
            pattern_height = len(pattern)
            pattern_width = len(pattern[0])
            if pattern_width > grid_width or pattern_height > grid_height:
                continue
            for offset_y in range(grid_height - pattern_height + 1):
                for offset_x in range(grid_width - pattern_width + 1):
                    consumed: list[int] = []
                    matched = True
                    for y in range(grid_height):
                        for x in range(grid_width):
                            index = y * grid_width + x
                            inside = (
                                offset_x <= x < offset_x + pattern_width
                                and offset_y <= y < offset_y + pattern_height
                            )
                            expected = (
                                pattern[y - offset_y][x - offset_x]
                                if inside
                                else None
                            )
                            actual = items[index]
                            if expected is None:
                                if actual is not None:
                                    matched = False
                                    break
                            elif actual not in expected:
                                matched = False
                                break
                            else:
                                consumed.append(index)
                        if not matched:
                            break
                    if matched:
                        return RecipeMatch(
                            recipe,
                            tuple(consumed),
                            (offset_x, offset_y),
                            mirrored,
                        )
    return None


def crafting_result(
    grid: Sequence[ItemStack | str | None],
    width: int,
    height: int,
    *,
    table: bool = False,
) -> ItemStack | None:
    match = match_crafting_recipe(grid, width, height, table=table)
    return match.recipe.output if match is not None else None


def consume_crafting_grid(
    grid: Sequence[ItemStack | None],
    width: int,
    height: int,
    *,
    table: bool = False,
) -> GridCraftResult | None:
    """Return one atomic craft result without mutating the supplied grid."""

    match = match_crafting_recipe(grid, width, height, table=table)
    if match is None:
        return None
    updated = list(grid)
    for index in match.consumed_slots:
        stack = updated[index]
        if stack is None:
            raise AssertionError("Recipe match referenced an empty grid slot")
        updated[index] = (
            stack.with_count(stack.count - 1)
            if stack.count > 1
            else None
        )
    return GridCraftResult(tuple(updated), match.recipe.output, match)


def consume_furnace_grid(
    grid: Sequence[ItemStack | None],
    width: int,
    height: int,
    recipe: CraftingRecipe,
) -> GridCraftResult | None:
    """Validate and consume one selected furnace recipe atomically.

    Furnace recipes do not have a shaped workbench pattern, but their input
    still has to be present in the visible grid.  Unrelated occupied cells
    reject the craft; additional quantities of a valid input may remain for
    the next smelt.
    """

    grid_width = int(width)
    grid_height = int(height)
    if not 1 <= grid_width <= 3 or not 1 <= grid_height <= 3:
        raise ValueError("Crafting grids must be between 1x1 and 3x3")
    if len(grid) != grid_width * grid_height:
        raise ValueError("Crafting-grid length does not match its dimensions")
    if not recipe.requires_furnace:
        return None

    allowed = {
        item for ingredient in recipe.ingredients for item in ingredient.items
    }
    occupied = [stack for stack in grid if stack is not None]
    if not occupied or any(stack.item not in allowed for stack in occupied):
        return None

    available: dict[str, int] = {}
    for stack in occupied:
        available[stack.item] = available.get(stack.item, 0) + stack.count

    # Allocate interchangeable ingredient tags without a greedy-order bias.
    units = tuple(
        ingredient.items
        for ingredient in recipe.ingredients
        for _ in range(ingredient.count)
    )
    allocation: dict[str, int] = {}

    def allocate(unit: int) -> bool:
        if unit >= len(units):
            return True
        for item in units[unit]:
            if available.get(item, 0) <= 0:
                continue
            available[item] -= 1
            allocation[item] = allocation.get(item, 0) + 1
            if allocate(unit + 1):
                return True
            allocation[item] -= 1
            if allocation[item] == 0:
                del allocation[item]
            available[item] += 1
        return False

    if not allocate(0):
        return None

    updated = list(grid)
    consumed_slots: list[int] = []
    remaining = dict(allocation)
    for index, stack in enumerate(updated):
        if stack is None:
            continue
        taken = min(stack.count, remaining.get(stack.item, 0))
        if taken <= 0:
            continue
        remaining[stack.item] -= taken
        consumed_slots.append(index)
        updated[index] = (
            stack.with_count(stack.count - taken)
            if stack.count > taken
            else None
        )
    match = RecipeMatch(recipe, tuple(consumed_slots), (0, 0), False)
    return GridCraftResult(tuple(updated), recipe.output, match)


@dataclass(frozen=True, slots=True)
class DurabilityResult:
    item: str | None = None
    old_damage: int = 0
    new_damage: int = 0
    applied: int = 0
    broke: bool = False

    @property
    def changed(self) -> bool:
        return self.applied > 0


@dataclass(frozen=True, slots=True)
class DamageResult:
    raw_damage: int
    final_damage: int
    absorbed_damage: int
    armor_wear: int = 0
    broken_items: tuple[str, ...] = ()


def _coerce_stack(
    value: ItemStack | Mapping[str, object] | None,
) -> ItemStack | None:
    if value is None or isinstance(value, ItemStack):
        return value
    if not isinstance(value, Mapping):
        raise TypeError("Inventory stacks must be ItemStack, mapping, or None")
    if "item" not in value:
        raise ValueError("Serialized item stack has no item key")
    return ItemStack(
        str(value["item"]),
        int(value.get("count", 1)),
        int(value.get("damage", 0)),
        value.get("contents"),
    )


class PlayerInventory:
    """Minecraft-style ordered inventory with aggregate compatibility APIs.

    Slots 0..8 are the hotbar and 9..35 are the main inventory.  Existing
    count-based callers remain valid; when such a caller exceeds physical
    capacity, the remainder is retained in a recoverable overflow queue rather
    than being silently discarded.  New gameplay should use :meth:`insert` and
    honor its returned remainder.
    """

    SLOT_COUNT: Final[int] = 36
    HOTBAR_SLOT_COUNT: Final[int] = 9

    def __init__(
        self,
        counts: Mapping[str, int] | None = None,
        *,
        slots: Sequence[ItemStack | Mapping[str, object] | None] | None = None,
        equipment: Mapping[str, ItemStack | Mapping[str, object] | None] | None = None,
        selected_hotbar_slot: int = 0,
        migration_overflow: Iterable[ItemStack | Mapping[str, object]] = (),
    ) -> None:
        if counts is not None and slots is not None:
            raise ValueError("Pass either legacy counts or ordered slots, not both")
        self._slots: list[ItemStack | None] = [None] * self.SLOT_COUNT
        self._equipment: dict[str, ItemStack | None] = {
            slot: None for slot in ARMOR_SLOTS
        }
        self._overflow: list[ItemStack] = []
        self._selected_hotbar_slot = 0
        self._revision = 0
        self.selected_hotbar_slot = selected_hotbar_slot

        if slots is not None:
            if len(slots) != self.SLOT_COUNT:
                raise ValueError(f"Inventory requires exactly {self.SLOT_COUNT} slots")
            for index, value in enumerate(slots):
                stack = _coerce_stack(value)
                self._slots[index] = self._validate_physical_stack(stack)
        elif counts is not None:
            for item, count in sorted(counts.items()):
                key = str(item)
                amount = int(count)
                if amount <= 0:
                    continue
                stack = ItemStack(key, amount)
                remainder = self.insert(stack)
                if remainder is not None:
                    self._append_overflow(remainder)

        for value in migration_overflow:
            stack = _coerce_stack(value)
            if stack is not None:
                self._append_overflow(stack)

        # A persisted overflow is a lossless transport mechanism, not a hidden
        # second inventory.  Promote it immediately when the restored spatial
        # inventory has room; later slot-removal paths maintain this invariant.
        self.drain_overflow()

        for slot, value in (equipment or {}).items():
            key = self._validate_armor_slot(slot)
            stack = _coerce_stack(value)
            if stack is not None:
                stack = self._validate_physical_stack(stack)
                if ITEM_DEFINITIONS[stack.item].armor_slot != key:
                    raise ValueError(f"{stack.item} cannot be equipped in {key}")
            self._equipment[key] = stack
        self._revision = 0

    @staticmethod
    def _validate_armor_slot(slot: str) -> str:
        key = str(slot)
        if key not in ARMOR_SLOTS:
            raise ValueError(f"Unknown armor slot: {slot}")
        return key

    @classmethod
    def _validate_index(cls, index: int) -> int:
        value = int(index)
        if not 0 <= value < cls.SLOT_COUNT:
            raise IndexError(f"Inventory slot must be 0..{cls.SLOT_COUNT - 1}")
        return value

    @staticmethod
    def _validate_physical_stack(stack: ItemStack | None) -> ItemStack | None:
        if stack is None:
            return None
        definition = ITEM_DEFINITIONS[stack.item]
        if stack.count > definition.stack_limit:
            raise ValueError(
                f"{stack.item} stack exceeds limit {definition.stack_limit}"
            )
        if definition.max_durability > 0 and stack.count != 1:
            raise ValueError("Damageable inventory slots must contain one item")
        return stack

    @staticmethod
    def _can_merge(first: ItemStack, second: ItemStack) -> bool:
        return (
            first.item == second.item
            and first.damage == second.damage
            and first.contents == second.contents
            and ITEM_DEFINITIONS[first.item].stack_limit > 1
        )

    @staticmethod
    def _quantity_stack(item: str, count: int, damage: int = 0, contents=None) -> ItemStack | None:
        return ItemStack(item, count, damage, contents) if count > 0 else None

    def _touch(self) -> None:
        self._revision += 1

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def selected_hotbar_slot(self) -> int:
        return self._selected_hotbar_slot

    @selected_hotbar_slot.setter
    def selected_hotbar_slot(self, value: int) -> None:
        slot = int(value)
        if not 0 <= slot < self.HOTBAR_SLOT_COUNT:
            raise ValueError("Selected hotbar slot must be 0..8")
        changed = hasattr(self, "_selected_hotbar_slot") and slot != self._selected_hotbar_slot
        self._selected_hotbar_slot = slot
        if changed and hasattr(self, "_revision"):
            self._touch()

    @property
    def selected_stack(self) -> ItemStack | None:
        return self._slots[self._selected_hotbar_slot]

    @property
    def held_item_key(self) -> str | None:
        stack = self.selected_stack
        return stack.item if stack is not None else None

    def slot(self, index: int) -> ItemStack | None:
        return self._slots[self._validate_index(index)]

    def slot_snapshot(self) -> tuple[ItemStack | None, ...]:
        return tuple(self._slots)

    @property
    def slots(self) -> tuple[ItemStack | None, ...]:
        return self.slot_snapshot()

    def equipment_slot(self, slot: str) -> ItemStack | None:
        return self._equipment[self._validate_armor_slot(slot)]

    def equipment_snapshot(self) -> dict[str, ItemStack | None]:
        return {slot: self._equipment[slot] for slot in ARMOR_SLOTS}

    @property
    def equipment(self) -> dict[str, ItemStack | None]:
        return self.equipment_snapshot()

    def overflow_snapshot(self) -> tuple[ItemStack, ...]:
        return tuple(self._overflow)

    @property
    def migration_overflow(self) -> tuple[ItemStack, ...]:
        return self.overflow_snapshot()

    def _iter_storage(self) -> Iterator[ItemStack]:
        yield from (stack for stack in self._slots if stack is not None)
        yield from self._overflow

    def drain_overflow(self) -> bool:
        """Promote queued stacks into mergeable/free slots in stable order.

        Overflow exists so legacy and shutdown migrations never discard an
        item.  It must not remain invisible after capacity becomes available.
        Existing slots are merged first, then empty slots are filled from the
        lowest index, while overflow record order is preserved exactly.
        """

        if not self._overflow:
            return False
        working = list(self._slots)
        retained: list[ItemStack] = []
        for queued in self._overflow:
            remaining = queued.count
            limit = item_stack_limit(queued.item)
            if limit > 1:
                for index, current in enumerate(working):
                    if current is None or not self._can_merge(current, queued):
                        continue
                    moved = min(remaining, limit - current.count)
                    if moved:
                        working[index] = current.with_count(current.count + moved)
                        remaining -= moved
                    if not remaining:
                        break
            if remaining:
                for index, current in enumerate(working):
                    if current is not None:
                        continue
                    moved = min(remaining, limit)
                    working[index] = self._validate_physical_stack(
                        queued.with_count(moved)
                    )
                    remaining -= moved
                    if not remaining:
                        break
            while remaining:
                amount = min(remaining, limit)
                retained.append(queued.with_count(amount))
                remaining -= amount

        changed = working != self._slots or retained != self._overflow
        if changed:
            self._slots = working
            self._overflow = retained
            self._touch()
        return changed

    def count(self, item: str) -> int:
        key = str(item)
        return sum(stack.count for stack in self._iter_storage() if stack.item == key)

    def count_block(self, block_id: int) -> int:
        return self.count(block_item_key(block_id))

    def has(self, item: str, count: int = 1) -> bool:
        return self.count(item) >= max(1, int(count))

    def has_block(self, block_id: int, count: int = 1) -> bool:
        return self.has(block_item_key(block_id), count)

    def set_count(self, item: str, count: int) -> None:
        key = str(item)
        if key not in ITEM_DEFINITIONS:
            raise ValueError(f"Unknown item: {key}")
        amount = int(count)
        changed = False
        for index, stack in enumerate(self._slots):
            if stack is not None and stack.item == key:
                self._slots[index] = None
                changed = True
        retained = [stack for stack in self._overflow if stack.item != key]
        changed = changed or len(retained) != len(self._overflow)
        self._overflow = retained
        if changed:
            self._touch()
            self.drain_overflow()
        if amount > 0:
            self.add(key, amount)

    def available_capacity(self, item: str, damage: int = 0) -> int:
        stack = ItemStack(str(item), 1, int(damage))
        limit = item_stack_limit(stack.item)
        capacity = sum(limit for value in self._slots if value is None)
        if limit > 1:
            capacity += sum(
                limit - value.count
                for value in self._slots
                if value is not None and self._can_merge(value, stack)
            )
        return capacity

    def insert(
        self,
        stack: ItemStack,
        *,
        preferred_slots: Iterable[int] | None = None,
        allow_partial: bool = True,
    ) -> ItemStack | None:
        """Insert into physical slots and return a lossless remainder."""

        incoming = stack.with_count(stack.count)
        indices = (
            tuple(dict.fromkeys(self._validate_index(index) for index in preferred_slots))
            if preferred_slots is not None
            else tuple(range(self.SLOT_COUNT))
        )
        limit = item_stack_limit(incoming.item)
        capacity = sum(limit for index in indices if self._slots[index] is None)
        if limit > 1:
            capacity += sum(
                limit - existing.count
                for index in indices
                if (existing := self._slots[index]) is not None
                and self._can_merge(existing, incoming)
            )
        if not allow_partial and capacity < incoming.count:
            return incoming

        working = list(self._slots)
        remaining = incoming.count
        if limit > 1:
            for index in indices:
                existing = working[index]
                if existing is None or not self._can_merge(existing, incoming):
                    continue
                moved = min(remaining, limit - existing.count)
                if moved:
                    working[index] = existing.with_count(existing.count + moved)
                    remaining -= moved
                if not remaining:
                    break
        if remaining:
            for index in indices:
                if working[index] is not None:
                    continue
                moved = min(remaining, limit)
                working[index] = self._validate_physical_stack(
                    incoming.with_count(moved)
                )
                remaining -= moved
                if not remaining:
                    break
        if working != self._slots:
            self._slots = working
            self._touch()
        return self._quantity_stack(incoming.item, remaining, incoming.damage, incoming.contents)

    def _append_overflow(self, stack: ItemStack) -> None:
        remaining = int(stack.count)
        limit = item_stack_limit(stack.item)
        while remaining > 0:
            amount = min(remaining, limit)
            self._overflow.append(stack.with_count(amount))
            remaining -= amount
        self._touch()

    def add(self, item: str, count: int = 1) -> ItemStack:
        stack = ItemStack(item, count)
        remainder = self.insert(stack)
        if remainder is not None:
            # Compatibility callers historically had unbounded capacity. Keep
            # their items recoverable while new world-pickup code uses insert().
            self._append_overflow(remainder)
        return stack

    def add_block(self, block_id: int, count: int = 1) -> ItemStack:
        return self.add(block_item_key(block_id), count)

    def add_stacks(self, stacks: Iterable[ItemStack]) -> tuple[ItemStack, ...]:
        added: list[ItemStack] = []
        for stack in stacks:
            validated = stack.with_count(stack.count)
            remainder = self.insert(validated)
            if remainder is not None:
                self._append_overflow(remainder)
            added.append(validated)
        return tuple(added)

    def remove(self, item: str, count: int = 1, *, damaged_only: bool = False) -> bool:
        key = str(item)
        if key not in ITEM_DEFINITIONS:
            raise ValueError(f"Unknown item: {key}")
        amount = max(1, int(count))
        available = sum(
            stack.count for stack in self._iter_storage()
            if stack.item == key and (not damaged_only or stack.damage > 0)
        )
        if available < amount:
            return False
        working_slots = list(self._slots)
        working_overflow = list(self._overflow)
        remaining = amount
        for index, stack in enumerate(working_slots):
            if stack is None or stack.item != key or (damaged_only and stack.damage <= 0):
                continue
            taken = min(stack.count, remaining)
            working_slots[index] = (
                stack.with_count(stack.count - taken)
                if stack.count > taken
                else None
            )
            remaining -= taken
            if not remaining:
                break
        if remaining:
            for index, stack in enumerate(working_overflow):
                if stack.item != key or (damaged_only and stack.damage <= 0):
                    continue
                taken = min(stack.count, remaining)
                working_overflow[index] = (
                    stack.with_count(stack.count - taken)
                    if stack.count > taken
                    else None
                )
                remaining -= taken
                if not remaining:
                    break
        self._slots = working_slots
        self._overflow = [stack for stack in working_overflow if stack is not None]
        self._touch()
        self.drain_overflow()
        return True

    def remove_block(self, block_id: int, count: int = 1) -> bool:
        return self.remove(block_item_key(block_id), count)

    def snapshot(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for stack in self._iter_storage():
            counts[stack.item] = counts.get(stack.item, 0) + stack.count
        return {key: counts[key] for key in sorted(counts)}

    def stacks(self) -> tuple[ItemStack, ...]:
        return tuple(self._iter_storage())

    def set_slot(self, index: int, stack: ItemStack | None) -> None:
        slot = self._validate_index(index)
        value = self._validate_physical_stack(stack)
        if self._slots[slot] != value:
            self._slots[slot] = value
            self._touch()
            self.drain_overflow()

    def extract_slot(self, index: int, count: int | None = None) -> ItemStack | None:
        slot = self._validate_index(index)
        stack = self._slots[slot]
        if stack is None:
            return None
        amount = stack.count if count is None else max(1, min(stack.count, int(count)))
        extracted = stack.with_count(amount)
        self._slots[slot] = (
            stack.with_count(stack.count - amount)
            if amount < stack.count
            else None
        )
        self._touch()
        self.drain_overflow()
        return extracted

    def split_half(self, index: int) -> ItemStack | None:
        stack = self.slot(index)
        return self.extract_slot(index, math.ceil(stack.count / 2)) if stack else None

    def swap_slots(self, first: int, second: int) -> bool:
        a = self._validate_index(first)
        b = self._validate_index(second)
        if a == b or self._slots[a] == self._slots[b]:
            return False
        self._slots[a], self._slots[b] = self._slots[b], self._slots[a]
        self._touch()
        return True

    exchange_slots = swap_slots

    def click_slot(
        self,
        index: int,
        cursor: ItemStack | None,
        *,
        button: Literal["left", "right"] = "left",
    ) -> ItemStack | None:
        """Apply one Minecraft-style slot click and return the new cursor."""

        slot = self._validate_index(index)
        if button not in {"left", "right"}:
            raise ValueError("Slot button must be 'left' or 'right'")
        current = self._slots[slot]
        if cursor is None:
            return self.split_half(slot) if button == "right" else self.extract_slot(slot)

        carried = cursor.with_count(cursor.count)
        limit = item_stack_limit(carried.item)
        if current is None:
            placed = 1 if button == "right" else min(carried.count, limit)
            self._slots[slot] = self._validate_physical_stack(
                carried.with_count(placed)
            )
            self._touch()
            return self._quantity_stack(
                carried.item, carried.count - placed, carried.damage, carried.contents
            )

        if self._can_merge(current, carried) and current.count < limit:
            placed = min(1 if button == "right" else carried.count, limit - current.count)
            self._slots[slot] = current.with_count(current.count + placed)
            self._touch()
            return self._quantity_stack(
                carried.item, carried.count - placed, carried.damage, carried.contents
            )

        if button == "left" and carried.count <= limit:
            self._slots[slot] = self._validate_physical_stack(carried)
            self._touch()
            return current
        return carried

    def merge_or_swap(self, index: int, cursor: ItemStack) -> ItemStack | None:
        return self.click_slot(index, cursor, button="left")

    def place_one(self, index: int, cursor: ItemStack) -> ItemStack | None:
        return self.click_slot(index, cursor, button="right")

    def drag_distribute(
        self,
        indices: Iterable[int],
        cursor: ItemStack,
        *,
        mode: Literal["even", "one"] = "even",
    ) -> ItemStack | None:
        """Distribute a cursor stack over unique compatible slots."""

        if mode not in {"even", "one"}:
            raise ValueError("Drag mode must be 'even' or 'one'")
        carried = cursor.with_count(cursor.count)
        targets = tuple(dict.fromkeys(self._validate_index(index) for index in indices))
        working = list(self._slots)
        remaining = carried.count
        limit = item_stack_limit(carried.item)
        rounds = 1 if mode == "one" else carried.count
        for _ in range(rounds):
            progressed = False
            for index in targets:
                if not remaining:
                    break
                current = working[index]
                if current is None:
                    working[index] = carried.with_count(1)
                    remaining -= 1
                    progressed = True
                elif self._can_merge(current, carried) and current.count < limit:
                    working[index] = current.with_count(current.count + 1)
                    remaining -= 1
                    progressed = True
            if not progressed or not remaining:
                break
        if working != self._slots:
            self._slots = working
            self._touch()
        return self._quantity_stack(carried.item, remaining, carried.damage, carried.contents)

    def transfer_slot(self, source: int, targets: Iterable[int]) -> ItemStack | None:
        """Shift-transfer a slot into targets, leaving any remainder in source."""

        source_index = self._validate_index(source)
        stack = self._slots[source_index]
        if stack is None:
            return None
        target_indices = tuple(
            index
            for index in dict.fromkeys(self._validate_index(value) for value in targets)
            if index != source_index
        )
        self._slots[source_index] = None
        remainder = self.insert(stack, preferred_slots=target_indices)
        self._slots[source_index] = remainder
        self._touch()
        self.drain_overflow()
        return remainder

    def click_equipment(
        self,
        armor_slot: str,
        cursor: ItemStack | None,
        *,
        button: Literal["left", "right"] = "left",
    ) -> ItemStack | None:
        key = self._validate_armor_slot(armor_slot)
        if button not in {"left", "right"}:
            raise ValueError("Equipment button must be 'left' or 'right'")
        current = self._equipment[key]
        if cursor is None:
            if current is not None:
                self._equipment[key] = None
                self._touch()
            return current
        carried = cursor.with_count(cursor.count)
        if ITEM_DEFINITIONS[carried.item].armor_slot != key:
            return carried
        if current is not None and button == "right":
            return carried
        # Replacing an equipped item requires the cursor's single slot to hold
        # the displaced piece.  Reject multi-item cursors before mutating so a
        # failed swap neither bumps the revision nor briefly changes equipment.
        if current is not None and carried.count != 1:
            return carried
        self._equipment[key] = carried.with_count(1)
        self._touch()
        remainder = self._quantity_stack(
            carried.item, carried.count - 1, carried.damage, carried.contents
        )
        if current is None:
            return remainder
        return current

    def equip_from_slot(self, index: int, armor_slot: str | None = None) -> bool:
        source = self._validate_index(index)
        stack = self._slots[source]
        if stack is None:
            return False
        target = armor_slot or ITEM_DEFINITIONS[stack.item].armor_slot
        if not target or ITEM_DEFINITIONS[stack.item].armor_slot != target:
            return False
        key = self._validate_armor_slot(target)
        current = self._equipment[key]
        self._equipment[key] = stack
        self._slots[source] = current
        self._touch()
        self.drain_overflow()
        return True

    def unequip(self, armor_slot: str, preferred_slot: int | None = None) -> bool:
        key = self._validate_armor_slot(armor_slot)
        stack = self._equipment[key]
        if stack is None:
            return False
        targets = None if preferred_slot is None else (self._validate_index(preferred_slot),)
        remainder = self.insert(stack, preferred_slots=targets, allow_partial=False)
        if remainder is not None:
            return False
        self._equipment[key] = None
        self._touch()
        return True

    @property
    def armor_points(self) -> int:
        return sum(
            ITEM_DEFINITIONS[stack.item].armor_points
            for stack in self._equipment.values()
            if stack is not None
        )

    @property
    def armor_toughness(self) -> float:
        return sum(
            ITEM_DEFINITIONS[stack.item].armor_toughness
            for stack in self._equipment.values()
            if stack is not None
        )

    @staticmethod
    def _damaged_stack(stack: ItemStack, amount: int) -> tuple[ItemStack | None, DurabilityResult]:
        definition = ITEM_DEFINITIONS[stack.item]
        wear = max(0, int(amount))
        if wear == 0 or definition.max_durability <= 0:
            return stack, DurabilityResult(item=stack.item, old_damage=stack.damage, new_damage=stack.damage)
        new_damage = min(definition.max_durability, stack.damage + wear)
        applied = new_damage - stack.damage
        broke = new_damage >= definition.max_durability
        return (
            None if broke else ItemStack(stack.item, 1, new_damage),
            DurabilityResult(
                item=stack.item,
                old_damage=stack.damage,
                new_damage=new_damage,
                applied=applied,
                broke=broke,
            ),
        )

    def damage_slot(
        self,
        index: int,
        amount: int = 1,
        *,
        expected: ItemStack | None = None,
    ) -> DurabilityResult:
        slot = self._validate_index(index)
        stack = self._slots[slot]
        if stack is None or (expected is not None and stack != expected):
            return DurabilityResult()
        updated, result = self._damaged_stack(stack, amount)
        if result.changed:
            self._slots[slot] = updated
            self._touch()
            if updated is None:
                self.drain_overflow()
        return result

    def damage_selected(
        self, amount: int = 1, *, expected: ItemStack | None = None
    ) -> DurabilityResult:
        return self.damage_slot(
            self._selected_hotbar_slot, amount, expected=expected
        )

    def damage_equipment(self, armor_slot: str, amount: int = 1) -> DurabilityResult:
        key = self._validate_armor_slot(armor_slot)
        stack = self._equipment[key]
        if stack is None:
            return DurabilityResult()
        updated, result = self._damaged_stack(stack, amount)
        if result.changed:
            self._equipment[key] = updated
            self._touch()
        return result

    def resolve_damage(
        self,
        amount: int | float,
        *,
        bypass_armor: bool = False,
        wear_armor: bool = True,
    ) -> DamageResult:
        raw = max(0, int(math.ceil(float(amount))))
        if raw <= 0:
            return DamageResult(0, 0, 0)
        points = 0 if bypass_armor else self.armor_points
        toughness = 0.0 if bypass_armor else self.armor_toughness
        effective = min(
            20.0,
            max(points / 5.0, points - raw / (2.0 + toughness / 4.0)),
        )
        final = raw if bypass_armor else max(1, int(math.ceil(raw * (1.0 - effective / 25.0))))
        wear = max(1, raw // 4) if points and wear_armor else 0
        broken: list[str] = []
        if wear:
            for slot in ARMOR_SLOTS:
                equipped = self._equipment[slot]
                if equipped is None or equipped.definition.armor_points == 0:
                    continue
                result = self.damage_equipment(slot, wear)
                if result.broke and result.item is not None:
                    broken.append(result.item)
        return DamageResult(raw, final, raw - final, wear, tuple(broken))

    def _recipe_after_counts(self, recipe: CraftingRecipe, times: int = 1) -> dict[str, int] | None:
        remaining = self.snapshot()
        available_counts = dict(remaining)
        if recipe.requires_damaged_inputs:
            available_counts = {}
            for stack in self._iter_storage():
                if stack.damage > 0:
                    available_counts[stack.item] = available_counts.get(stack.item, 0) + stack.count
        multiplier = max(1, int(times))
        for ingredient in recipe.ingredients:
            needed = ingredient.count * multiplier
            for item in ingredient.items:
                available = available_counts.get(item, 0)
                taken = min(available, needed)
                if taken:
                    available_counts[item] = available - taken
                    remaining[item] -= taken
                    needed -= taken
                if needed == 0:
                    break
            if needed:
                return None
        return remaining

    def can_craft(
        self,
        recipe: str | CraftingRecipe,
        *,
        table: bool = False,
        furnace: bool = False,
        times: int = 1,
    ) -> bool:
        selected = RECIPES_BY_KEY[recipe] if isinstance(recipe, str) else recipe
        if selected.requires_table and not table:
            return False
        if selected.requires_furnace and not furnace:
            return False
        return self._recipe_after_counts(selected, times) is not None

    def craft(
        self,
        recipe: str | CraftingRecipe,
        *,
        table: bool = False,
        furnace: bool = False,
        times: int = 1,
    ) -> ItemStack | None:
        selected = RECIPES_BY_KEY[recipe] if isinstance(recipe, str) else recipe
        multiplier = max(1, int(times))
        if selected.requires_table and not table:
            return None
        if selected.requires_furnace and not furnace:
            return None
        remaining = self._recipe_after_counts(selected, multiplier)
        if remaining is None:
            return None
        before_slots = list(self._slots)
        before_overflow = list(self._overflow)
        before_revision = self._revision
        current = self.snapshot()
        for item, count in current.items():
            consumed = count - remaining.get(item, 0)
            if consumed > 0 and not self.remove(
                item, consumed, damaged_only=selected.requires_damaged_inputs,
            ):
                self._slots = before_slots
                self._overflow = before_overflow
                self._revision = before_revision
                return None
        output = ItemStack(selected.output.item, selected.output.count * multiplier)
        try:
            self.add(output.item, output.count)
        except (TypeError, ValueError):
            self._slots = before_slots
            self._overflow = before_overflow
            self._revision = before_revision
            raise
        return output

    def best_food(self) -> str | None:
        available = (
            (definition.food_healing, item)
            for item, definition in ITEM_DEFINITIONS.items()
            if definition.food_healing > 0 and self.has(item)
        )
        return max(available, default=(0, ""))[1] or None

    def best_tool(self, block_id: int) -> str | None:
        represented = base_item_block_id(block_id)
        value = int(block_id) if represented is None else represented
        rule = BLOCK_MINING_RULES.get(value)
        if rule is None:
            return None
        shears_effective = value in _SHEARS_FAST_BLOCKS
        if not rule.effective_tool and not shears_effective:
            return None
        candidates = [
            (definition.mining_speed, definition.tool_tier, item)
            for item, definition in ITEM_DEFINITIONS.items()
            if self.has(item)
            and (
                definition.tool_class == rule.effective_tool
                or (shears_effective and definition.tool_class == "shears")
            )
        ]
        # Shear speeds are special tag values, so compare the actual effective
        # speed rather than the base ItemDefinition speed.
        ranked = [
            (_effective_speed(value, item), tier, item)
            for _base_speed, tier, item in candidates
        ]
        return max(ranked, default=(0.0, 0, ""))[2] or None


@dataclass(frozen=True, slots=True)
class BlockMiningRule:
    hardness: float
    effective_tool: str = ""
    required_tool_tier: int = 0

    @property
    def requires_correct_tool_for_drops(self) -> bool:
        return self.required_tool_tier > 0


def _rules(block_ids: Sequence[int], hardness: float, tool: str = "", tier: int = 0) -> dict[int, BlockMiningRule]:
    return {int(block_id): BlockMiningRule(float(hardness), tool, int(tier)) for block_id in block_ids}


BLOCK_MINING_RULES: Final[dict[int, BlockMiningRule]] = {
    **_rules((END_STONE, END_STONE_BRICKS), 3.0, "pickaxe", 1),
    **_rules((PURPUR_BLOCK, PURPUR_PILLAR, PURPUR_STAIRS, PURPUR_SLAB), 1.5, "pickaxe", 1),
    **_rules((SHULKER_BOX,), 2.0, "pickaxe"),
    **_rules((END_ROD, ITEM_FRAME, VILLAGE_TORCH), 0.0),
    **_rules((CHORUS_PLANT, CHORUS_FLOWER), 0.4, "axe"),
    **_rules((END_PORTAL_FRAME, END_PORTAL_FRAME_EYE), -1.0),
    **_rules((GRASS, GRAVEL, CLAY), 0.6, "shovel"),
    **_rules((DIRT, SAND), 0.5, "shovel"),
    **_rules((PATH,), 0.65, "shovel"),
    **_rules((FARMLAND,), 0.6, "shovel"),
    **_rules((SNOW,), 0.2, "shovel", 1),
    **_rules((SOUL_SAND,), 0.5, "shovel"),
    **_rules((STONE, STONE_BRICKS, MOSSY_STONE_BRICKS, CRACKED_STONE_BRICKS), 1.5, "pickaxe", 1),
    **_rules((COBBLESTONE, MOSSY_COBBLE, BRICK, NETHER_BRICKS), 2.0, "pickaxe", 1),
    **_rules((SANDSTONE, SANDSTONE_BRICKS), 0.8, "pickaxe", 1),
    **_rules((QUARTZ_BLOCK,), 0.8, "pickaxe", 1),
    **_rules((COAL_ORE,), 3.0, "pickaxe", 1),
    **_rules((IRON_ORE,), 3.0, "pickaxe", 2),
    **_rules((GOLD_ORE, DIAMOND_ORE, EMERALD_ORE), 3.0, "pickaxe", 3),
    **_rules((IRON_BLOCK,), 5.0, "pickaxe", 2),
    **_rules((GOLD_BLOCK,), 3.0, "pickaxe", 3),
    **_rules((DIAMOND_BLOCK, EMERALD_BLOCK), 5.0, "pickaxe", 3),
    **_rules((OBSIDIAN,), 50.0, "pickaxe", 4),
    **_rules((FURNACE,), 3.5, "pickaxe", 1),
    **_rules((SPAWNER,), 5.0, "pickaxe", 1),
    **_rules((WITHER_SKELETON_SKULL,), 1.0),
    **_rules((NETHERRACK,), 0.4, "pickaxe", 1),
    **_rules((NETHER_GOLD_ORE,), 3.0, "pickaxe", 1),
    **_rules((PACKED_MUD,), 1.0, "pickaxe"),
    **_rules((TERRACOTTA,), 1.25, "pickaxe", 1),
    **_rules((GLOWSTONE, LAMP_BLOCK), 0.3),
    **_rules((PLANKS, SPRUCE_PLANKS, DARK_PLANKS, WARPED_PLANKS, CRIMSON_PLANKS,
              LOG, SPRUCE_LOG, DARK_LOG, WARPED_STEM, CRIMSON_STEM), 2.0, "axe"),
    **_rules((CHEST, CRAFTING_TABLE), 2.5, "axe"),
    **_rules((BOOKSHELF,), 1.5, "axe"),
    **_rules((PUMPKIN, JACK_O_LANTERN), 1.0, "axe"),
    **_rules((LEAVES, SPRUCE_LEAVES, DARK_LEAVES), 0.2, "hoe"),
    **_rules((WOOL, RED_WOOL, BLUE_WOOL, GREEN_WOOL, BLACK_WOOL), 0.8),
    **_rules((HAY_BALE,), 0.5, "hoe"),
    **_rules((GLASS, MAGENTA_STAINED_GLASS), 0.3),
    **_rules((MAGENTA_WALL_BANNER,), 1.0, "axe"),
    **_rules((DRAGON_WALL_HEAD,), 1.0),
    **_rules((CACTUS,), 0.4),
    **_rules((BED,), 0.2),
    **_rules((TNT,), 0.0),
    **_rules((POPPY,), 0.0),
    **_rules((OAK_DOOR,), 3.0, "axe"),
    **_rules((RAIL,), 0.7, "pickaxe"),
    **_rules((COBWEB,), 4.0, "sword", 1),
}

_SHEARS_FAST_BLOCKS: Final[frozenset[int]] = frozenset({
    LEAVES, SPRUCE_LEAVES, DARK_LEAVES, COBWEB,
    WOOL, RED_WOOL, BLUE_WOOL, GREEN_WOOL, BLACK_WOOL,
})


def _effective_speed(block_id: int, tool: str | None) -> float:
    represented = base_item_block_id(block_id)
    value = int(block_id) if represented is None else represented
    rule = BLOCK_MINING_RULES.get(value, BlockMiningRule(1.5))
    definition = ITEM_DEFINITIONS.get(str(tool)) if tool else None
    if value == COBWEB and definition and definition.tool_class in {"sword", "shears"}:
        return 15.0
    if definition and definition.tool_class == "shears" and value in _SHEARS_FAST_BLOCKS:
        return 15.0 if value in {LEAVES, SPRUCE_LEAVES, DARK_LEAVES} else 5.0
    if definition and definition.tool_class == rule.effective_tool:
        return float(definition.mining_speed)
    return 1.0


def mining_time_seconds(block_id: int, tool: str | None = None) -> float:
    """Return the installed Java client's tick-rounded break time."""

    represented = base_item_block_id(block_id)
    value = int(block_id) if represented is None else represented
    rule = BLOCK_MINING_RULES.get(value, BlockMiningRule(1.5))
    if rule.hardness < 0:
        return math.inf
    if rule.hardness == 0:
        return 0.05
    correct_for_drops = tool_allows_drop(value, tool)
    speed = _effective_speed(value, tool)
    divisor = 30.0 if correct_for_drops else 100.0
    progress_per_tick = speed / rule.hardness / divisor
    ticks = max(1, math.ceil(1.0 / progress_per_tick - 1e-12))
    return ticks / 20.0


def tool_allows_drop(block_id: int, tool: str | None = None) -> bool:
    represented = base_item_block_id(block_id)
    value = int(block_id) if represented is None else represented
    rule = BLOCK_MINING_RULES.get(value, BlockMiningRule(1.5))
    if value == COBWEB:
        definition = ITEM_DEFINITIONS.get(str(tool)) if tool else None
        return bool(definition and definition.tool_class in {"sword", "shears"})
    if not rule.requires_correct_tool_for_drops:
        return True
    definition = ITEM_DEFINITIONS.get(str(tool)) if tool else None
    return bool(
        definition
        and definition.tool_class == rule.effective_tool
        and definition.tool_tier >= rule.required_tool_tier
    )


def block_drop_item(block_id: int, tool: str | None = None) -> str | None:
    """Resolve the collectible produced by a mined block.

    This covers the material transformations needed for a complete survival
    progression instead of turning every ore into a placeable ore cube.
    """

    value = int(block_id)
    represented = base_item_block_id(value)
    if represented is None or not tool_allows_drop(value, tool):
        return None
    if represented in (GLASS, MAGENTA_STAINED_GLASS, SPAWNER):
        return None
    if represented == COBWEB:
        # Native loot preserves a cobweb with shears; a sword frees one string.
        return block_item_key(COBWEB) if ITEM_DEFINITIONS[str(tool)].tool_class == "shears" else "string"
    transformed = {
        GRASS: block_item_key(DIRT),
        STONE: block_item_key(COBBLESTONE),
        COAL_ORE: "coal",
        IRON_ORE: "raw_iron",
        GOLD_ORE: "raw_gold",
        NETHER_GOLD_ORE: "gold_nugget",
        DIAMOND_ORE: "diamond",
        EMERALD_ORE: "emerald",
        WITHER_SKELETON_SKULL: "wither_skeleton_skull",
        POPPY: "poppy",
        CHORUS_PLANT: "chorus_fruit",
    }
    return transformed.get(represented, block_item_key(represented))


def block_drop_stack(
    block_id: int, tool: str | None = None, *, rng: random.Random,
) -> ItemStack | None:
    """Roll one mined-block stack using the interaction's persistent RNG.

    Base, unenchanted drops mirror the installed Minecraft loot tables:
    Nether gold gives 2–6 nuggets; gravel replaces itself with flint 10% of
    the time. Tool eligibility is checked before consuming any random roll.
    """

    item = block_drop_item(block_id, tool)
    if item is None:
        return None
    if int(block_id) == NETHER_GOLD_ORE:
        return ItemStack(item, rng.randint(2, 6))
    if int(block_id) == GRAVEL and rng.random() < 0.1:
        return ItemStack("flint")
    return ItemStack(item)


def recipe_ingredients_text(recipe: CraftingRecipe) -> str:
    return " + ".join(f"{part.display_name} x{part.count}" for part in recipe.ingredients)


_MASK_64 = (1 << 64) - 1


def _splitmix64(value: int) -> int:
    value = (int(value) + 0x9E3779B97F4A7C15) & _MASK_64
    value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & _MASK_64
    value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & _MASK_64
    return (value ^ (value >> 31)) & _MASK_64


def chest_loot_seed(world_seed: int, dimension: str, position: tuple[int, int, int], chest_seed: int = 0) -> int:
    x, y, z = map(int, position)
    value = int(world_seed) & _MASK_64
    value ^= (x * 0xD6E8FEB86659FD93) & _MASK_64
    value ^= (y * 0x94D049BB133111EB) & _MASK_64
    value ^= (z * 0xA5A3564E27F8862D) & _MASK_64
    value ^= int(chest_seed) & _MASK_64
    for byte in str(dimension).encode("utf-8"):
        value = _splitmix64(value ^ byte)
    return _splitmix64(value)


class _LootRng:
    def __init__(self, seed: int) -> None:
        self.state = int(seed) & _MASK_64

    def next(self) -> int:
        self.state = _splitmix64(self.state)
        return self.state

    def range(self, minimum: int, maximum: int) -> int:
        low, high = int(minimum), int(maximum)
        if high < low:
            raise ValueError("Loot range maximum must not be below minimum")
        return low + self.next() % (high - low + 1)

    def chance(self, numerator: int, denominator: int) -> bool:
        if not 0 <= numerator <= denominator or denominator <= 0:
            raise ValueError("Invalid loot probability")
        return self.next() % denominator < numerator


def _merge(stacks: Iterable[ItemStack]) -> tuple[ItemStack, ...]:
    counts: dict[str, int] = {}
    order: list[str] = []
    for stack in stacks:
        if stack.item not in counts:
            order.append(stack.item)
            counts[stack.item] = 0
        counts[stack.item] += stack.count
    return tuple(ItemStack(item, counts[item]) for item in order if counts[item] > 0)


def generated_chest_loot(
    kind: str,
    *,
    world_seed: int,
    dimension: str,
    position: tuple[int, int, int],
    chest_seed: int = 0,
) -> tuple[ItemStack, ...]:
    """Return deterministic loot for a generated structure chest."""

    normalized = str(kind).strip().lower()
    if normalized in {"ruined_portal", "portal_chest"}:
        normalized = "portal"
    if normalized.startswith("village_"):
        normalized = normalized.removeprefix("village_")
    rng = _LootRng(chest_loot_seed(world_seed, dimension, position, chest_seed))
    stacks: list[ItemStack] = []

    if normalized in {"end_city", "end_city_treasure", "end_ship", "end_city_ship"}:
        stacks.extend((ItemStack("iron_ingot", rng.range(4, 8)), ItemStack("gold_ingot", rng.range(2, 6)),
                       ItemStack("diamond", rng.range(2, 5)), ItemStack("ender_pearl", rng.range(2, 6))))
        if rng.chance(1, 2):
            stacks.append(ItemStack("diamond_pickaxe"))
        if rng.chance(1, 2):
            stacks.append(ItemStack("diamond_chestplate"))
        return _merge(stacks)
    if normalized in {"stronghold", "stronghold_library", "stronghold_corridor"}:
        stacks.extend((ItemStack("ender_pearl", rng.range(1, 3)), ItemStack("iron_ingot", rng.range(1, 5)), ItemStack("bread", rng.range(2, 5))))
        if "library" in normalized:
            stacks.extend((ItemStack("book", rng.range(3, 8)), ItemStack("paper", rng.range(4, 12))))
        return _merge(stacks)
    if normalized == "portal":
        stacks.append(ItemStack("flint_and_steel", 1))
        if rng.chance(2, 3):
            stacks.append(ItemStack("iron_ingot", rng.range(1, 3)))
        if rng.chance(1, 4):
            stacks.append(ItemStack("emerald", 1))
        return _merge(stacks)
    if normalized in {"mineshaft", "abandoned_mineshaft"}:
        # A supported-item subset of the installed abandoned-mineshaft table:
        # supplies stay useful without inventing unsupported rails or enchantments.
        stacks.append(ItemStack(block_item_key(RAIL), rng.range(4, 8)))
        stacks.append(ItemStack("coal", rng.range(3, 8)))
        stacks.append(ItemStack("bread", rng.range(1, 3)))
        if rng.chance(2, 3):
            stacks.append(ItemStack("iron_ingot", rng.range(1, 5)))
        if rng.chance(1, 3):
            stacks.append(ItemStack("gold_ingot", rng.range(1, 3)))
        if rng.chance(1, 8):
            stacks.append(ItemStack("iron_pickaxe"))
        if rng.chance(1, 12):
            stacks.append(ItemStack("diamond", rng.range(1, 2)))
        return _merge(stacks)
    if normalized in {"fortress", "nether_fortress"}:
        stacks.append(ItemStack("gold_ingot", rng.range(1, 4)))
        stacks.append(ItemStack("iron_ingot", rng.range(1, 4)))
        stacks.append(ItemStack(block_item_key(NETHER_BRICKS), rng.range(2, 6)))
        if rng.chance(2, 3):
            stacks.append(ItemStack("bread", rng.range(1, 3)))
        if rng.chance(1, 3):
            stacks.append(ItemStack("flint_and_steel", 1))
        if rng.chance(1, 5):
            stacks.append(ItemStack("diamond", 1))
        return _merge(stacks)
    if normalized in {"bastion", "bastion_remnant"}:
        stacks.append(ItemStack("gold_ingot", rng.range(2, 7)))
        stacks.append(ItemStack(block_item_key(GILDED_BLACKSTONE), rng.range(1, 3)))
        stacks.append(ItemStack(block_item_key(BLACKSTONE), rng.range(3, 9)))
        stacks.append(ItemStack(block_item_key(OBSIDIAN), rng.range(1, 3)))
        if rng.chance(1, 4):
            stacks.append(ItemStack("diamond", 1))
        return _merge(stacks)
    if normalized == "smithy":
        stacks.append(ItemStack("iron_ingot", rng.range(2, 6)))
        stacks.append(ItemStack("bread", rng.range(1, 3)))
        if rng.chance(1, 2):
            stacks.append(ItemStack("apple", rng.range(1, 2)))
        if rng.chance(1, 3):
            stacks.append(ItemStack("emerald", rng.range(1, 2)))
        return _merge(stacks)
    if normalized == "library":
        stacks.append(ItemStack("bread", rng.range(1, 4)))
        stacks.append(ItemStack("apple", rng.range(1, 3)))
        if rng.chance(1, 2):
            stacks.append(ItemStack("emerald", 1))
        if rng.chance(1, 2):
            stacks.append(ItemStack("wheat", rng.range(2, 5)))
        return _merge(stacks)
    if normalized == "house":
        stacks.append(ItemStack("bread", rng.range(1, 4)))
        if rng.chance(3, 4):
            stacks.append(ItemStack("potato", rng.range(2, 7)))
        if rng.chance(2, 3):
            stacks.append(ItemStack("wheat", rng.range(2, 6)))
        if rng.chance(1, 2):
            stacks.append(ItemStack("apple", rng.range(1, 2)))
        if rng.chance(1, 5):
            stacks.append(ItemStack("emerald", 1))
        return _merge(stacks)
    return ()


__all__ = (
    "ARMOR_SLOTS",
    "BLOCK_MINING_RULES",
    "CRAFTING_RECIPES",
    "ITEM_DEFINITIONS",
    "ITEM_DISPLAY_NAMES",
    "RECIPES_BY_KEY",
    "SHULKER_BOX_ITEM",
    "SHULKER_SLOT_COUNT",
    "BlockMiningRule",
    "CraftingRecipe",
    "DamageResult",
    "DurabilityResult",
    "GridCraftResult",
    "ItemDefinition",
    "ItemStack",
    "PlayerInventory",
    "RecipeIngredient",
    "RecipeMatch",
    "block_drop_item",
    "block_drop_stack",
    "block_id_from_item",
    "block_item_key",
    "chest_loot_seed",
    "consume_crafting_grid",
    "crafting_result",
    "generated_chest_loot",
    "item_display_name",
    "item_stack_limit",
    "item_stack_from_record",
    "item_stack_record",
    "match_crafting_recipe",
    "mining_time_seconds",
    "placement_item_key",
    "recipe_ingredients_text",
    "tool_allows_drop",
)
