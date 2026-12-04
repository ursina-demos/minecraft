"""Pure villager professions, trades, and nearby-conversation rules.

The module deliberately has no Ursina dependency.  Runtime code supplies small
snapshots of villagers and an inventory implementing :class:`TradeInventory`;
the deterministic rules can therefore be shared by the real game and headless
tests without creating UI, mob, or persistence import cycles.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from collections import deque
from enum import Enum
import hashlib
import math
from types import MappingProxyType
from typing import Callable, Final, Iterable, Literal, Mapping, Protocol, runtime_checkable

from block_types import (
    BED, BED_HEAD, BED_BLOCK_IDS, BED_FOOT_BLOCK_IDS, BOOKSHELF, BRICK,
    CLAY, CLOSED_DOOR_BLOCK_IDS, GLASS, GLOWSTONE, LAVA, OAK_DOOR, OAK_DOOR_OPEN,
    OAK_DOOR_TOP, OAK_DOOR_TOP_OPEN, STONE, VILLAGE_WHITE_BED,
    VILLAGE_WHITE_BED_HEAD, VILLAGE_YELLOW_BED, VILLAGE_YELLOW_BED_HEAD,
    WATER, WOOL, is_solid_block,
)
from loot import ItemStack, PlayerInventory
from world_objects import horizontal_facing_vector


_MAX_COUNT: Final[int] = 2**31 - 1


def _block_item(block_id: int) -> str:
    return f"block:{int(block_id)}"


def _require_key(value: object, label: str) -> str:
    key = str(value).strip()
    if not key or len(key) > 128:
        raise ValueError(f"{label} must be a nonempty key of at most 128 characters")
    return key


def _require_count(value: object, label: str, *, allow_zero: bool = False) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be an integer")
    try:
        count = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be an integer") from exc
    minimum = 0 if allow_zero else 1
    if count < minimum or count > _MAX_COUNT:
        qualifier = "nonnegative" if allow_zero else "positive"
        raise ValueError(f"{label} must be a {qualifier} 32-bit integer")
    return count


def _stable_u64(*parts: object) -> int:
    """Hash structured scalar values without relying on Python's salted hash."""

    digest = hashlib.blake2b(digest_size=8, person=b"vx-villager")
    for part in parts:
        payload = str(part).encode("utf-8")
        digest.update(len(payload).to_bytes(4, "big"))
        digest.update(payload)
    return int.from_bytes(digest.digest(), "big")


@dataclass(frozen=True, slots=True)
class TradeItem:
    item: str
    count: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "item", _require_key(self.item, "Trade item"))
        object.__setattr__(self, "count", _require_count(self.count, "Trade item count"))


@dataclass(frozen=True, slots=True)
class TradeOffer:
    key: str
    profession_key: str
    display_name: str
    costs: tuple[TradeItem, ...]
    output: TradeItem
    max_uses: int = 12

    def __post_init__(self) -> None:
        key = _require_key(self.key, "Trade offer key")
        profession = _require_key(self.profession_key, "Trade profession key")
        display_name = str(self.display_name).strip()
        costs = tuple(self.costs)
        if not display_name:
            raise ValueError("Trade offer display name must not be empty")
        if not costs:
            raise ValueError("A trade offer must require at least one item")
        if any(not isinstance(cost, TradeItem) for cost in costs):
            raise ValueError("Trade offer costs must be TradeItem values")
        if not isinstance(self.output, TradeItem):
            raise ValueError("Trade offer output must be a TradeItem value")
        if len({cost.item for cost in costs}) != len(costs):
            raise ValueError("A trade offer must not repeat an input item")
        if self.output.item in {cost.item for cost in costs}:
            raise ValueError("A trade offer must not output one of its input items")
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "profession_key", profession)
        object.__setattr__(self, "display_name", display_name)
        object.__setattr__(self, "costs", costs)
        object.__setattr__(self, "max_uses", _require_count(self.max_uses, "Trade max uses"))


@dataclass(frozen=True, slots=True)
class VillagerProfession:
    key: str
    display_name: str
    texture_key: str
    worksite_hint: str
    offers: tuple[TradeOffer, ...]

    def __post_init__(self) -> None:
        key = _require_key(self.key, "Profession key")
        display_name = str(self.display_name).strip()
        texture_key = _require_key(self.texture_key, "Profession texture key")
        worksite = str(self.worksite_hint).strip()
        offers = tuple(self.offers)
        if not display_name or not worksite:
            raise ValueError("Profession display name and worksite hint must not be empty")
        if not offers:
            raise ValueError("A profession must expose at least one trade")
        if any(not isinstance(offer, TradeOffer) for offer in offers):
            raise ValueError("Profession offers must be TradeOffer values")
        if any(offer.profession_key != key for offer in offers):
            raise ValueError("Every profession offer must use the owning profession key")
        if len({offer.key for offer in offers}) != len(offers):
            raise ValueError("Profession trade keys must be unique")
        object.__setattr__(self, "key", key)
        object.__setattr__(self, "display_name", display_name)
        object.__setattr__(self, "texture_key", texture_key)
        object.__setattr__(self, "worksite_hint", worksite)
        object.__setattr__(self, "offers", offers)


def _trade(
    profession: str,
    key: str,
    label: str,
    costs: tuple[tuple[str, int], ...],
    output: tuple[str, int],
    *,
    max_uses: int = 12,
) -> TradeOffer:
    return TradeOffer(
        key,
        profession,
        label,
        tuple(TradeItem(item, count) for item, count in costs),
        TradeItem(*output),
        max_uses,
    )


_PROFESSION_SEQUENCE: Final[tuple[VillagerProfession, ...]] = (
    VillagerProfession(
        "farmer",
        "Farmer",
        "farmer",
        "farm",
        (
            _trade("farmer", "farmer_wheat", "20 Wheat -> Emerald", (("wheat", 20),), ("emerald", 1), max_uses=16),
            _trade("farmer", "farmer_bread", "Emerald -> 6 Bread", (("emerald", 1),), ("bread", 6), max_uses=16),
        ),
    ),
    VillagerProfession(
        "librarian",
        "Librarian",
        "librarian",
        "library",
        (
            _trade(
                "librarian",
                "librarian_bookshelf",
                "3 Emeralds -> Bookshelf",
                (("emerald", 3),),
                (_block_item(BOOKSHELF), 1),
            ),
            _trade(
                "librarian",
                "librarian_book_buyback",
                "Bookshelf -> Emerald",
                ((_block_item(BOOKSHELF), 1),),
                ("emerald", 1),
                max_uses=8,
            ),
        ),
    ),
    VillagerProfession(
        "fletcher",
        "Fletcher",
        "fletcher",
        "market",
        (
            _trade(
                "fletcher",
                "fletcher_sticks",
                "32 Sticks -> Emerald",
                (("stick", 32),),
                ("emerald", 1),
                max_uses=16,
            ),
            _trade(
                "fletcher",
                "fletcher_arrows",
                "Emerald -> 16 Arrows",
                (("emerald", 1),),
                ("arrow", 16),
                max_uses=16,
            ),
        ),
    ),
    VillagerProfession(
        "toolsmith",
        "Toolsmith",
        "toolsmith",
        "smithy",
        (
            _trade(
                "toolsmith",
                "toolsmith_stone_pickaxe",
                "2 Emeralds -> Stone Pickaxe",
                (("emerald", 2),),
                ("stone_pickaxe", 1),
            ),
            _trade(
                "toolsmith",
                "toolsmith_iron_pickaxe",
                "6 Emeralds + Iron -> Iron Pickaxe",
                (("emerald", 6), ("iron_ingot", 1)),
                ("iron_pickaxe", 1),
                max_uses=8,
            ),
        ),
    ),
    VillagerProfession(
        "mason",
        "Mason",
        "mason",
        "village square",
        (
            _trade(
                "mason",
                "mason_stone",
                "20 Stone -> Emerald",
                ((_block_item(STONE), 20),),
                ("emerald", 1),
                max_uses=16,
            ),
            _trade(
                "mason",
                "mason_clay",
                "10 Clay -> Emerald",
                ((_block_item(CLAY), 10),),
                ("emerald", 1),
                max_uses=16,
            ),
            _trade(
                "mason",
                "mason_bricks",
                "Emerald -> 10 Bricks",
                (("emerald", 1),),
                (_block_item(BRICK), 10),
            ),
        ),
    ),
    VillagerProfession(
        "cleric",
        "Cleric",
        "cleric",
        "temple tower",
        (
            _trade(
                "cleric",
                "cleric_gold",
                "3 Gold Ingots -> Emerald",
                (("gold_ingot", 3),),
                ("emerald", 1),
                max_uses=12,
            ),
            _trade(
                "cleric",
                "cleric_glowstone",
                "4 Emeralds -> 2 Glowstone",
                (("emerald", 4),),
                (_block_item(GLOWSTONE), 2),
                max_uses=12,
            ),
        ),
    ),
    VillagerProfession(
        "armorer",
        "Armorer",
        "armorer",
        "armory",
        (
            _trade(
                "armorer", "armorer_iron_helmet", "5 Emeralds -> Iron Helmet",
                (("emerald", 5),), ("iron_helmet", 1), max_uses=8,
            ),
            _trade(
                "armorer", "armorer_iron_chestplate", "9 Emeralds -> Iron Chestplate",
                (("emerald", 9),), ("iron_chestplate", 1), max_uses=8,
            ),
            _trade(
                "armorer", "armorer_iron_boots", "4 Emeralds -> Iron Boots",
                (("emerald", 4),), ("iron_boots", 1), max_uses=8,
            ),
        ),
    ),
    VillagerProfession(
        "butcher",
        "Butcher",
        "butcher",
        "butcher shop",
        (
            _trade(
                "butcher", "butcher_porkchop", "14 Raw Porkchops -> Emerald",
                (("raw_porkchop", 14),), ("emerald", 1), max_uses=16,
            ),
            _trade(
                "butcher", "butcher_chicken", "14 Raw Chicken -> Emerald",
                (("raw_chicken", 14),), ("emerald", 1), max_uses=16,
            ),
            _trade(
                "butcher", "butcher_cooked_porkchop", "Emerald -> 5 Cooked Porkchops",
                (("emerald", 1),), ("cooked_porkchop", 5), max_uses=16,
            ),
        ),
    ),
    VillagerProfession(
        "cartographer",
        "Cartographer",
        "cartographer",
        "map room",
        (
            _trade(
                "cartographer", "cartographer_paper", "24 Paper -> Emerald",
                (("paper", 24),), ("emerald", 1), max_uses=16,
            ),
            _trade(
                "cartographer", "cartographer_glass", "11 Glass -> Emerald",
                ((_block_item(GLASS), 11),), ("emerald", 1), max_uses=16,
            ),
        ),
    ),
    VillagerProfession(
        "fisherman",
        "Fisherman",
        "fisherman",
        "riverbank",
        (
            _trade(
                "fisherman", "fisherman_string", "20 String -> Emerald",
                (("string", 20),), ("emerald", 1), max_uses=16,
            ),
            _trade(
                "fisherman", "fisherman_coal", "10 Coal -> Emerald",
                (("coal", 10),), ("emerald", 1), max_uses=16,
            ),
        ),
    ),
    VillagerProfession(
        "leatherworker",
        "Leatherworker",
        "leatherworker",
        "tannery",
        (
            _trade(
                "leatherworker", "leatherworker_leather", "6 Leather -> Emerald",
                (("leather", 6),), ("emerald", 1), max_uses=16,
            ),
            _trade(
                "leatherworker", "leatherworker_boots", "3 Emeralds -> Leather Boots",
                (("emerald", 3),), ("leather_boots", 1),
            ),
            _trade(
                "leatherworker", "leatherworker_chestplate", "7 Emeralds -> Leather Chestplate",
                (("emerald", 7),), ("leather_chestplate", 1),
            ),
        ),
    ),
    VillagerProfession(
        "shepherd",
        "Shepherd",
        "shepherd",
        "sheep pasture",
        (
            _trade(
                "shepherd", "shepherd_wool", "18 White Wool -> Emerald",
                ((_block_item(WOOL), 18),), ("emerald", 1), max_uses=16,
            ),
            _trade(
                "shepherd", "shepherd_shears", "2 Emeralds -> Shears",
                (("emerald", 2),), ("shears", 1),
            ),
            _trade(
                "shepherd", "shepherd_white_wool", "Emerald -> 4 White Wool",
                (("emerald", 1),), (_block_item(WOOL), 4), max_uses=16,
            ),
        ),
    ),
    VillagerProfession(
        "weaponsmith",
        "Weaponsmith",
        "weaponsmith",
        "weapon forge",
        (
            _trade(
                "weaponsmith", "weaponsmith_iron_sword", "4 Emeralds + Iron -> Iron Sword",
                (("emerald", 4), ("iron_ingot", 1)), ("iron_sword", 1), max_uses=8,
            ),
            _trade(
                "weaponsmith", "weaponsmith_iron_axe", "5 Emeralds + Iron -> Iron Axe",
                (("emerald", 5), ("iron_ingot", 1)), ("iron_axe", 1), max_uses=8,
            ),
        ),
    ),
)

PROFESSION_ORDER: Final[tuple[str, ...]] = tuple(
    profession.key for profession in _PROFESSION_SEQUENCE
)
PROFESSIONS: Final[Mapping[str, VillagerProfession]] = MappingProxyType(
    {profession.key: profession for profession in _PROFESSION_SEQUENCE}
)
TRADE_OFFERS: Final[Mapping[str, TradeOffer]] = MappingProxyType(
    {
        offer.key: offer
        for profession in _PROFESSION_SEQUENCE
        for offer in profession.offers
    }
)


def profession_by_key(key: str) -> VillagerProfession:
    try:
        return PROFESSIONS[str(key)]
    except KeyError as exc:
        raise ValueError(f"Unknown villager profession: {key}") from exc


def trade_offer_by_key(key: str) -> TradeOffer:
    try:
        return TRADE_OFFERS[str(key)]
    except KeyError as exc:
        raise ValueError(f"Unknown villager trade: {key}") from exc


def offers_for_profession(key: str) -> tuple[TradeOffer, ...]:
    return profession_by_key(key).offers


def validate_trade_catalog(known_items: Iterable[str]) -> None:
    """Validate all offer item keys against the runtime's item registry."""

    known = {str(item) for item in known_items}
    if len(TRADE_OFFERS) != sum(len(value.offers) for value in PROFESSIONS.values()):
        raise ValueError("Villager trade offer keys are not globally unique")
    missing = sorted(
        {
            item.item
            for offer in TRADE_OFFERS.values()
            for item in (*offer.costs, offer.output)
            if item.item not in known
        }
    )
    if missing:
        raise ValueError(f"Villager trades reference unknown items: {', '.join(missing)}")


@dataclass(frozen=True, slots=True)
class VillagerProfile:
    villager_id: str
    profession: VillagerProfession
    dimension: str
    village_home: tuple[int, int]
    resident_index: int

    def __post_init__(self) -> None:
        villager_id = _require_key(self.villager_id, "Villager id")
        if not isinstance(self.profession, VillagerProfession):
            raise ValueError("Villager profile profession must be a VillagerProfession")
        dimension = _require_key(self.dimension, "Dimension")
        try:
            home_x, home_z = self.village_home
        except (TypeError, ValueError) as exc:
            raise ValueError("Village home must contain exactly x and z") from exc
        if any(
            isinstance(value, bool)
            for value in (home_x, home_z, self.resident_index)
        ):
            raise ValueError("Village coordinates and resident index must be integers")
        index = int(self.resident_index)
        if index < 0:
            raise ValueError("Resident index must be nonnegative")
        object.__setattr__(self, "villager_id", villager_id)
        object.__setattr__(self, "dimension", dimension)
        object.__setattr__(self, "village_home", (int(home_x), int(home_z)))
        object.__setattr__(self, "resident_index", index)

    @property
    def display_name(self) -> str:
        return f"{self.profession.display_name} Villager"


def _assignment_parts(
    world_seed: int,
    dimension: str,
    village_home: tuple[int, int],
    resident_index: int,
) -> tuple[int, str, int, int, int]:
    if isinstance(world_seed, bool):
        raise ValueError("World seed must be an integer")
    seed = int(world_seed)
    dimension_name = _require_key(dimension, "Dimension")
    try:
        home_x, home_z = village_home
    except (TypeError, ValueError) as exc:
        raise ValueError("Village home must contain exactly x and z") from exc
    if any(isinstance(value, bool) for value in (home_x, home_z, resident_index)):
        raise ValueError("Village coordinates and resident index must be integers")
    home_x, home_z, index = int(home_x), int(home_z), int(resident_index)
    if index < 0:
        raise ValueError("Resident index must be nonnegative")
    return seed, dimension_name, home_x, home_z, index


def villager_identity(
    world_seed: int,
    dimension: str,
    village_home: tuple[int, int],
    resident_index: int,
) -> str:
    """Return a stable identity independent of ``PYTHONHASHSEED`` and profile."""

    parts = _assignment_parts(world_seed, dimension, village_home, resident_index)
    first = _stable_u64("identity-a", *parts)
    second = _stable_u64("identity-b", *parts)
    return f"villager-{first:016x}{second:016x}"


def assign_villager_profile(
    world_seed: int,
    dimension: str,
    village_home: tuple[int, int],
    resident_index: int,
    *,
    known_professions: Mapping[str, str] | None = None,
    unused_villager_ids: Iterable[str] = (),
) -> VillagerProfile:
    """Assign diverse, repeatable professions within one deterministic village.

    ``resident_index`` is the villager's village-local ordinal, not the global
    mob-pool slot.  This keeps the first villagers identical when switching
    between the RPi and desktop profiles, whose non-villager pool sizes differ.
    Saved IDs keep their recorded profession even when the roster expands.
    Other residents fill unused jobs before repeating; reserving a complete
    cycle makes the result independent of spawn order and population budget.
    Duplicate records with no completed trades may take an unused job while
    keeping their ID. Completed trades always retain their original job.
    """

    seed, dimension_name, home_x, home_z, index = _assignment_parts(
        world_seed, dimension, village_home, resident_index
    )
    count = len(_PROFESSION_SEQUENCE)
    offset = _stable_u64(
        "profession", seed, dimension_name, home_x, home_z
    ) % count
    strides = tuple(step for step in range(1, count) if math.gcd(step, count) == 1)
    stride = strides[_stable_u64(
        "profession-step", seed, dimension_name, home_x, home_z,
    ) % len(strides)]
    sequence = tuple(
        _PROFESSION_SEQUENCE[(offset + stride * step) % count]
        for step in range(count)
    )
    profession = sequence[index % count]
    identifier = villager_identity(seed, dimension_name, (home_x, home_z), index)
    if known_professions:
        cycle_start = index - index % count
        pinned: dict[int, VillagerProfession] = {}
        pinned_ids: dict[int, str] = {}
        for ordinal in range(cycle_start, cycle_start + count):
            resident_id = villager_identity(
                seed, dimension_name, (home_x, home_z), ordinal,
            )
            key = known_professions.get(resident_id)
            if key is not None:
                pinned[ordinal] = profession_by_key(key)
                pinned_ids[ordinal] = resident_id
        unused = frozenset(unused_villager_ids)
        occupied: set[str] = set()
        for ordinal in sorted(
            pinned, key=lambda value: (pinned_ids[value] in unused, value),
        ):
            key = pinned[ordinal].key
            if key in occupied and pinned_ids[ordinal] in unused:
                del pinned[ordinal]
            else:
                occupied.add(key)
        if index in pinned:
            profession = pinned[index]
        elif pinned:
            reserved = {value.key for value in pinned.values()}
            available = deque(
                value for value in sequence if value.key not in reserved
            )
            for ordinal in range(cycle_start, index + 1):
                if ordinal not in pinned:
                    profession = available.popleft()
    return VillagerProfile(
        identifier,
        profession,
        dimension_name,
        (home_x, home_z),
        index,
    )


@runtime_checkable
class TradeInventory(Protocol):
    """Minimal synchronous inventory surface required by trade commits."""

    def count(self, item: str) -> int:
        ...

    def set_count(self, item: str, count: int) -> None:
        ...


class TradeCode(str, Enum):
    READY = "ready"
    SUCCESS = "success"
    INVALID_REPETITIONS = "invalid_repetitions"
    OUT_OF_STOCK = "out_of_stock"
    MISSING_ITEMS = "missing_items"
    INVENTORY_FULL = "inventory_full"
    STALE_INVENTORY = "stale_inventory"
    COMMIT_FAILED = "commit_failed"


@dataclass(frozen=True, slots=True)
class _SpatialTradeState:
    slots: tuple[ItemStack | None, ...]
    equipment: tuple[tuple[str, ItemStack | None], ...]
    overflow: tuple[ItemStack, ...]
    selected_hotbar_slot: int
    revision: int


def _spatial_trade_state(inventory: PlayerInventory) -> _SpatialTradeState:
    return _SpatialTradeState(
        inventory.slot_snapshot(),
        tuple(inventory.equipment_snapshot().items()),
        inventory.overflow_snapshot(),
        inventory.selected_hotbar_slot,
        inventory.revision,
    )


def _restore_spatial_trade_state(
    inventory: PlayerInventory, state: _SpatialTradeState
) -> None:
    # PlayerInventory has no public whole-state replacement operation. Its
    # constructor and per-slot setters drain overflow, so they cannot restore
    # an exact transaction snapshot without moving otherwise untouched items.
    inventory._slots = list(state.slots)
    inventory._equipment = dict(state.equipment)
    inventory._overflow = list(state.overflow)
    inventory._selected_hotbar_slot = state.selected_hotbar_slot
    inventory._revision = state.revision


def _apply_spatial_trade(
    inventory: PlayerInventory, offer: TradeOffer, repetitions: int
) -> bool:
    for cost in offer.costs:
        if not inventory.remove(cost.item, cost.count * repetitions):
            raise ValueError("Inventory rejected the requested trade payment")
    return inventory.insert(
        ItemStack(offer.output.item, offer.output.count * repetitions),
        allow_partial=False,
    ) is None


def _simulate_spatial_trade(
    inventory: PlayerInventory, offer: TradeOffer, repetitions: int
) -> tuple[_SpatialTradeState, _SpatialTradeState | None]:
    before = _spatial_trade_state(inventory)
    simulated = PlayerInventory()
    _restore_spatial_trade_state(simulated, before)
    after = (
        _spatial_trade_state(simulated)
        if _apply_spatial_trade(simulated, offer, repetitions)
        else None
    )
    return before, after


@dataclass(frozen=True, slots=True)
class TradePlan:
    offer: TradeOffer
    repetitions: int
    uses_before: int
    uses_after: int
    code: TradeCode
    before_counts: tuple[tuple[str, int], ...] = ()
    after_counts: tuple[tuple[str, int], ...] = ()
    missing: tuple[TradeItem, ...] = ()
    _inventory_before: _SpatialTradeState | None = field(default=None, repr=False)
    _inventory_after: _SpatialTradeState | None = field(default=None, repr=False)

    @property
    def ready(self) -> bool:
        return self.code is TradeCode.READY

    @property
    def changes(self) -> dict[str, tuple[int, int]]:
        before = dict(self.before_counts)
        return {
            item: (before[item], count)
            for item, count in self.after_counts
            if before[item] != count
        }


@dataclass(frozen=True, slots=True)
class TradeResult:
    plan: TradePlan
    code: TradeCode
    committed: bool
    message: str = ""

    @property
    def success(self) -> bool:
        return self.committed and self.code is TradeCode.SUCCESS


class TradeAtomicityError(RuntimeError):
    """Raised only when an inventory rejects both a commit and its rollback."""


CapacityCheck = Callable[[Mapping[str, int]], bool]


def _inventory_count(inventory: TradeInventory, item: str) -> int:
    value = inventory.count(item)
    if isinstance(value, bool):
        raise ValueError("Inventory counts must be integers")
    count = int(value)
    if count < 0 or count > _MAX_COUNT:
        raise ValueError("Inventory counts must be nonnegative 32-bit integers")
    return count


def plan_trade(
    inventory: TradeInventory,
    offer: str | TradeOffer,
    *,
    repetitions: int = 1,
    uses: int = 0,
    capacity_check: CapacityCheck | None = None,
) -> TradePlan:
    """Prepare a non-mutating, compare-before-commit trade plan."""

    selected = trade_offer_by_key(offer) if isinstance(offer, str) else offer
    current_uses = _require_count(uses, "Trade uses", allow_zero=True)
    if isinstance(repetitions, bool):
        amount = 0
    else:
        try:
            amount = int(repetitions)
        except (TypeError, ValueError):
            amount = 0
    if amount <= 0:
        return TradePlan(
            selected,
            amount,
            current_uses,
            current_uses,
            TradeCode.INVALID_REPETITIONS,
        )
    if current_uses + amount > selected.max_uses:
        return TradePlan(
            selected,
            amount,
            current_uses,
            current_uses,
            TradeCode.OUT_OF_STOCK,
        )

    touched = sorted({selected.output.item, *(cost.item for cost in selected.costs)})
    before = {item: _inventory_count(inventory, item) for item in touched}
    missing = tuple(
        TradeItem(cost.item, cost.count * amount - before[cost.item])
        for cost in selected.costs
        if before[cost.item] < cost.count * amount
    )
    before_items = tuple(sorted(before.items()))
    if missing:
        return TradePlan(
            selected,
            amount,
            current_uses,
            current_uses,
            TradeCode.MISSING_ITEMS,
            before_items,
            before_items,
            missing,
        )

    after = dict(before)
    for cost in selected.costs:
        after[cost.item] -= cost.count * amount
    output_total = selected.output.count * amount
    if after[selected.output.item] > _MAX_COUNT - output_total:
        return TradePlan(
            selected,
            amount,
            current_uses,
            current_uses,
            TradeCode.INVENTORY_FULL,
            before_items,
            before_items,
        )
    after[selected.output.item] += output_total
    after_items = tuple(sorted(after.items()))
    if capacity_check is not None and not bool(capacity_check(MappingProxyType(after))):
        return TradePlan(
            selected,
            amount,
            current_uses,
            current_uses,
            TradeCode.INVENTORY_FULL,
            before_items,
            before_items,
        )
    inventory_before = inventory_after = None
    if isinstance(inventory, PlayerInventory):
        inventory_before, inventory_after = _simulate_spatial_trade(
            inventory, selected, amount
        )
        if inventory_after is None:
            return TradePlan(
                selected,
                amount,
                current_uses,
                current_uses,
                TradeCode.INVENTORY_FULL,
                before_items,
                before_items,
            )
    return TradePlan(
        selected,
        amount,
        current_uses,
        current_uses + amount,
        TradeCode.READY,
        before_items,
        after_items,
        _inventory_before=inventory_before,
        _inventory_after=inventory_after,
    )


def commit_trade(inventory: TradeInventory, plan: TradePlan) -> TradeResult:
    """Commit a ready plan atomically, rolling back a rejected mutation."""

    if not plan.ready:
        return TradeResult(plan, plan.code, False)
    before = dict(plan.before_counts)
    after = dict(plan.after_counts)
    if any(_inventory_count(inventory, item) != count for item, count in before.items()):
        return TradeResult(plan, TradeCode.STALE_INVENTORY, False)

    if isinstance(inventory, PlayerInventory):
        spatial_before, spatial_after = plan._inventory_before, plan._inventory_after
        if spatial_before is None:
            # A plan prepared against the minimal count protocol must still
            # respect physical capacity when committed to a player inventory.
            spatial_before, spatial_after = _simulate_spatial_trade(
                inventory, plan.offer, plan.repetitions
            )
        elif _spatial_trade_state(inventory) != spatial_before:
            return TradeResult(plan, TradeCode.STALE_INVENTORY, False)
        if spatial_after is None:
            return TradeResult(plan, TradeCode.INVENTORY_FULL, False)
        try:
            if not _apply_spatial_trade(inventory, plan.offer, plan.repetitions):
                raise ValueError("Inventory rejected the requested trade output")
            if _spatial_trade_state(inventory) != spatial_after:
                raise ValueError("Inventory did not retain the requested trade state")
        except Exception as exc:
            try:
                _restore_spatial_trade_state(inventory, spatial_before)
            except Exception as rollback_exc:  # pragma: no cover - defensive boundary
                raise TradeAtomicityError(
                    "Inventory rejected a trade and could not restore its original state"
                ) from rollback_exc
            return TradeResult(plan, TradeCode.COMMIT_FAILED, False, str(exc))
        return TradeResult(plan, TradeCode.SUCCESS, True)

    changed = tuple(item for item in sorted(before) if before[item] != after[item])
    try:
        for item in changed:
            inventory.set_count(item, after[item])
        if any(_inventory_count(inventory, item) != after[item] for item in changed):
            raise ValueError("Inventory did not retain the requested trade counts")
    except Exception as exc:
        rollback_errors: list[Exception] = []
        for item in reversed(changed):
            try:
                inventory.set_count(item, before[item])
            except Exception as rollback_exc:  # pragma: no cover - defensive boundary
                rollback_errors.append(rollback_exc)
        if rollback_errors:
            raise TradeAtomicityError(
                "Inventory rejected a trade and could not restore its original counts"
            ) from exc
        return TradeResult(plan, TradeCode.COMMIT_FAILED, False, str(exc))
    return TradeResult(plan, TradeCode.SUCCESS, True)


def execute_trade(
    inventory: TradeInventory,
    offer: str | TradeOffer,
    *,
    repetitions: int = 1,
    uses: int = 0,
    capacity_check: CapacityCheck | None = None,
) -> TradeResult:
    plan = plan_trade(
        inventory,
        offer,
        repetitions=repetitions,
        uses=uses,
        capacity_check=capacity_check,
    )
    return commit_trade(inventory, plan)


@dataclass(slots=True)
class TradeLedger:
    """Validated per-villager offer-use counters suitable for persistence."""

    profession_key: str
    _uses: dict[str, int] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        profession = profession_by_key(self.profession_key)
        self.profession_key = profession.key
        allowed = {offer.key: offer for offer in profession.offers}
        normalized: dict[str, int] = {}
        for offer_key, uses in dict(self._uses).items():
            key = _require_key(offer_key, "Trade offer key")
            if key not in allowed:
                raise ValueError(f"Trade {key} does not belong to {profession.key}")
            count = _require_count(uses, "Trade uses", allow_zero=True)
            if count > allowed[key].max_uses:
                raise ValueError(f"Trade {key} use count exceeds its maximum")
            if count:
                normalized[key] = count
        self._uses = normalized

    def uses_for(self, offer: str | TradeOffer) -> int:
        selected = trade_offer_by_key(offer) if isinstance(offer, str) else offer
        registered = trade_offer_by_key(selected.key)
        if selected != registered:
            raise ValueError(f"Trade {selected.key} does not match its registered offer")
        if selected.profession_key != self.profession_key:
            raise ValueError(
                f"Trade {selected.key} does not belong to {self.profession_key}"
            )
        return self._uses.get(selected.key, 0)

    def snapshot(self) -> dict[str, int]:
        return {key: self._uses[key] for key in sorted(self._uses)}

    def execute(
        self,
        inventory: TradeInventory,
        offer: str | TradeOffer,
        *,
        repetitions: int = 1,
        capacity_check: CapacityCheck | None = None,
    ) -> TradeResult:
        selected = trade_offer_by_key(offer) if isinstance(offer, str) else offer
        current_uses = self.uses_for(selected)
        result = execute_trade(
            inventory,
            selected,
            repetitions=repetitions,
            uses=current_uses,
            capacity_check=capacity_check,
        )
        if result.success:
            self._uses[selected.key] = result.plan.uses_after
        return result


PROFESSION_DIALOGUE: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        "farmer": (
            "The harvest looks good today.",
            "The wheat grows tallest beside the ditch.",
        ),
        "librarian": (
            "There is an empty chair in the library.",
            "I would take a good book over gold.",
        ),
        "fletcher": (
            "Straight arrows take a steady hand.",
            "Have you seen any good wood for shafts?",
        ),
        "toolsmith": (
            "My tools have plenty of work left in them.",
            "The forge is already hot.",
        ),
        "mason": (
            "That new stone suits the village square.",
            "Clay and stone make a sturdy wall.",
        ),
        "cleric": (
            "The lanterns look bright tonight.",
            "You can see every roof from the tower.",
        ),
        "armorer": (
            "A good helmet is handy in the forge and on the road.",
            "The new iron armor is ready.",
        ),
        "butcher": (
            "The next meal is in the oven.",
            "I need fresh stock for the market.",
        ),
        "cartographer": (
            "I wonder what lies over that hill.",
            "With a little paper I can map the new trails.",
        ),
        "fisherman": (
            "The river is quiet today.",
            "I need some string and coal.",
        ),
        "leatherworker": (
            "These boots are made for long walks.",
            "Good leather makes tough armor.",
        ),
        "shepherd": (
            "The sheep have grown thick coats again.",
            "Sharp shears save a lot of work.",
        ),
        "weaponsmith": (
            "A good sword starts with a well-forged blade.",
            "My axe is ready for the next job.",
        ),
    }
)
_DIALOGUE_REPLIES: Final[tuple[str, ...]] = (
    "That sounds good to me.",
    "I will let the others know.",
    "See you in the square later.",
    "I will take care of it.",
)


@dataclass(frozen=True, slots=True)
class VillagerPresence:
    villager_id: str
    profession_key: str
    dimension: str
    village_home: tuple[int, int] | None
    position: tuple[float, float, float]
    available: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "villager_id", _require_key(self.villager_id, "Villager id"))
        object.__setattr__(
            self, "profession_key", profession_by_key(self.profession_key).key
        )
        object.__setattr__(self, "dimension", _require_key(self.dimension, "Dimension"))
        if self.village_home is not None:
            try:
                home_x, home_z = self.village_home
            except (TypeError, ValueError) as exc:
                raise ValueError("Village home must contain exactly x and z") from exc
            if isinstance(home_x, bool) or isinstance(home_z, bool):
                raise ValueError("Village home coordinates must be integers")
            object.__setattr__(self, "village_home", (int(home_x), int(home_z)))
        try:
            x, y, z = (float(value) for value in self.position)
        except (TypeError, ValueError) as exc:
            raise ValueError("Villager position must contain exactly x, y, z") from exc
        if not all(math.isfinite(value) for value in (x, y, z)):
            raise ValueError("Villager position must be finite")
        object.__setattr__(self, "position", (x, y, z))
        object.__setattr__(self, "available", bool(self.available))


@dataclass(slots=True)
class ConversationState:
    partner_id: str | None = None
    remaining: float = 0.0
    cooldown_remaining: float = 0.0
    utterance_index: int = 0

    @property
    def active(self) -> bool:
        return self.partner_id is not None and self.remaining > 0.0


ConversationEventKind = Literal["start", "reply", "end"]


@dataclass(frozen=True, slots=True)
class ConversationEvent:
    kind: ConversationEventKind
    first_id: str
    second_id: str
    speaker_id: str | None = None
    listener_id: str | None = None
    text: str = ""
    display_seconds: float = 0.0

    @property
    def pair(self) -> tuple[str, str]:
        return self.first_id, self.second_id


@dataclass(frozen=True, slots=True)
class DialogueUtterance:
    speaker_id: str
    listener_id: str
    text: str


def dialogue_for_pair(
    first: VillagerPresence,
    second: VillagerPresence,
    *,
    seed: int = 0,
    sequence: int = 0,
) -> tuple[DialogueUtterance, DialogueUtterance]:
    """Choose a stable two-turn exchange for a nearby villager pair."""

    ordered = sorted((first, second), key=lambda participant: participant.villager_id)
    pair_hash = _stable_u64(
        "dialogue", seed, ordered[0].villager_id, ordered[1].villager_id, sequence
    )
    speaker, listener = (
        (ordered[0], ordered[1]) if pair_hash & 1 == 0 else (ordered[1], ordered[0])
    )
    lines = PROFESSION_DIALOGUE[speaker.profession_key]
    opening = lines[(pair_hash >> 1) % len(lines)]
    reply = _DIALOGUE_REPLIES[(pair_hash >> 9) % len(_DIALOGUE_REPLIES)]
    return (
        DialogueUtterance(speaker.villager_id, listener.villager_id, opening),
        DialogueUtterance(listener.villager_id, speaker.villager_id, reply),
    )


@dataclass(slots=True)
class _ConversationSession:
    first_id: str
    second_id: str
    utterances: tuple[DialogueUtterance, DialogueUtterance]
    duration: float
    reply_at: float
    cooldown: float
    elapsed: float = 0.0
    replied: bool = False


class ConversationCoordinator:
    """Pair nearby residents and advance two-turn conversations with cooldowns."""

    def __init__(
        self,
        *,
        seed: int = 0,
        max_distance: float = 4.5,
        break_distance: float | None = None,
        duration: float = 3.2,
        reply_at: float = 1.35,
        cooldown_range: tuple[float, float] = (15.0, 30.0),
        max_new_pairs: int | None = None,
    ) -> None:
        self.seed = int(seed)
        self.max_distance = float(max_distance)
        self.break_distance = float(
            break_distance if break_distance is not None else max_distance * 1.5
        )
        self.duration = float(duration)
        self.reply_at = float(reply_at)
        try:
            cooldown_min, cooldown_max = (float(value) for value in cooldown_range)
        except (TypeError, ValueError) as exc:
            raise ValueError("Conversation cooldown range must contain two numbers") from exc
        if not all(
            math.isfinite(value)
            for value in (
                self.max_distance,
                self.break_distance,
                self.duration,
                self.reply_at,
                cooldown_min,
                cooldown_max,
            )
        ):
            raise ValueError("Conversation timings and distances must be finite")
        if self.max_distance <= 0.0 or self.break_distance < self.max_distance:
            raise ValueError("Conversation break distance must cover the pairing distance")
        if self.duration <= 0.0 or not 0.0 < self.reply_at < self.duration:
            raise ValueError("Conversation reply time must fall inside its duration")
        if cooldown_min < 0.0 or cooldown_max < cooldown_min:
            raise ValueError("Conversation cooldown range is invalid")
        if max_new_pairs is not None and int(max_new_pairs) <= 0:
            raise ValueError("Maximum new conversation pairs must be positive")
        self.cooldown_range = (cooldown_min, cooldown_max)
        self.max_new_pairs = None if max_new_pairs is None else int(max_new_pairs)
        self._states: dict[str, ConversationState] = {}
        self._sessions: dict[tuple[str, str], _ConversationSession] = {}
        self._sequence = 0

    @property
    def active_pairs(self) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(self._sessions))

    def state_for(self, villager_id: str) -> ConversationState:
        key = _require_key(villager_id, "Villager id")
        return self._states.setdefault(key, ConversationState())

    @staticmethod
    def _distance_squared(first: VillagerPresence, second: VillagerPresence) -> float:
        return sum(
            (left - right) ** 2
            for left, right in zip(first.position, second.position)
        )

    @staticmethod
    def _same_village(first: VillagerPresence, second: VillagerPresence) -> bool:
        return (
            first.dimension == second.dimension
            and first.village_home is not None
            and first.village_home == second.village_home
        )

    def _cooldown_for(self, pair: tuple[str, str], sequence: int) -> float:
        low, high = self.cooldown_range
        if high <= low:
            return low
        unit = _stable_u64("cooldown", self.seed, *pair, sequence) / float(2**64 - 1)
        return low + (high - low) * unit

    def _end_session(
        self,
        pair: tuple[str, str],
        *,
        apply_cooldown: bool = True,
    ) -> ConversationEvent:
        session = self._sessions.pop(pair)
        for villager_id in pair:
            state = self.state_for(villager_id)
            state.partner_id = None
            state.remaining = 0.0
            state.utterance_index = 0
            if apply_cooldown:
                state.cooldown_remaining = max(
                    state.cooldown_remaining, session.cooldown
                )
        return ConversationEvent("end", *pair)

    def update(
        self,
        participants: Iterable[VillagerPresence],
        dt: float,
    ) -> tuple[ConversationEvent, ...]:
        """Advance sessions and greedily pair the nearest eligible residents."""

        elapsed = float(dt)
        if not math.isfinite(elapsed) or elapsed < 0.0:
            raise ValueError("Conversation delta time must be finite and nonnegative")
        present: dict[str, VillagerPresence] = {}
        for participant in participants:
            if participant.villager_id in present:
                raise ValueError(f"Duplicate villager presence: {participant.villager_id}")
            present[participant.villager_id] = participant
            self.state_for(participant.villager_id)

        for state in self._states.values():
            state.cooldown_remaining = max(0.0, state.cooldown_remaining - elapsed)

        events: list[ConversationEvent] = []
        for pair in tuple(sorted(self._sessions)):
            session = self._sessions.get(pair)
            if session is None:
                continue
            first = present.get(session.first_id)
            second = present.get(session.second_id)
            if (
                first is None
                or second is None
                or not first.available
                or not second.available
                or not self._same_village(first, second)
                or self._distance_squared(first, second)
                > self.break_distance * self.break_distance
            ):
                events.append(self._end_session(pair))
                continue

            session.elapsed += elapsed
            remaining = max(0.0, session.duration - session.elapsed)
            self.state_for(session.first_id).remaining = remaining
            self.state_for(session.second_id).remaining = remaining
            if not session.replied and session.elapsed >= session.reply_at:
                session.replied = True
                reply = session.utterances[1]
                self.state_for(session.first_id).utterance_index = 2
                self.state_for(session.second_id).utterance_index = 2
                events.append(
                    ConversationEvent(
                        "reply",
                        session.first_id,
                        session.second_id,
                        reply.speaker_id,
                        reply.listener_id,
                        reply.text,
                        max(0.1, session.duration - session.reply_at),
                    )
                )
            if session.elapsed >= session.duration:
                events.append(self._end_session(pair))

        eligible = [
            participant
            for participant in present.values()
            if participant.available
            and participant.village_home is not None
            and not self.state_for(participant.villager_id).active
            and self.state_for(participant.villager_id).cooldown_remaining <= 0.0
        ]
        edges: list[tuple[float, str, str]] = []
        for index, first in enumerate(eligible):
            for second in eligible[index + 1 :]:
                if not self._same_village(first, second):
                    continue
                distance_squared = self._distance_squared(first, second)
                if distance_squared <= self.max_distance * self.max_distance:
                    first_id, second_id = sorted(
                        (first.villager_id, second.villager_id)
                    )
                    edges.append((distance_squared, first_id, second_id))
        edges.sort()

        paired: set[str] = set()
        started = 0
        for _distance, first_id, second_id in edges:
            if first_id in paired or second_id in paired:
                continue
            if self.max_new_pairs is not None and started >= self.max_new_pairs:
                break
            first, second = present[first_id], present[second_id]
            pair = (first_id, second_id)
            sequence = self._sequence
            self._sequence += 1
            utterances = dialogue_for_pair(
                first, second, seed=self.seed, sequence=sequence
            )
            session = _ConversationSession(
                first_id,
                second_id,
                utterances,
                self.duration,
                self.reply_at,
                self._cooldown_for(pair, sequence),
            )
            self._sessions[pair] = session
            for villager_id, partner_id in (
                (first_id, second_id),
                (second_id, first_id),
            ):
                state = self.state_for(villager_id)
                state.partner_id = partner_id
                state.remaining = self.duration
                state.utterance_index = 1
            opening = utterances[0]
            events.append(
                ConversationEvent(
                    "start",
                    first_id,
                    second_id,
                    opening.speaker_id,
                    opening.listener_id,
                    opening.text,
                    self.reply_at,
                )
            )
            paired.update(pair)
            started += 1
        return tuple(events)


BedCell = tuple[int, int, int]
_BED_HEAD_FOR_FOOT = {
    BED: BED_HEAD,
    VILLAGE_WHITE_BED: VILLAGE_WHITE_BED_HEAD,
    VILLAGE_YELLOW_BED: VILLAGE_YELLOW_BED_HEAD,
}


@dataclass(frozen=True, slots=True)
class VillagerBed:
    foot: BedCell
    head: BedCell
    facing: int

    @property
    def sleep_position(self) -> tuple[float, float, float]:
        # The shared mob mesh is rooted at its feet. Laying it along the bed
        # leaves its head on the pillow and its back above the mattress.
        dx, _, dz = horizontal_facing_vector(self.facing)
        return (self.foot[0] + 0.5 - dx * 0.38,
                self.foot[1] + 0.88,
                self.foot[2] + 0.5 - dz * 0.38)


@dataclass(frozen=True, slots=True)
class VillagerSleepPlan:
    bed: VillagerBed
    phase: Literal["walking", "sleeping"]
    target_position: tuple[float, float, float]
    wake_position: tuple[float, float, float]


def villager_bed_at(world: object, cell: BedCell) -> VillagerBed | None:
    """Recognise a complete supported bed, including matching colour and yaw."""

    block_id = world.get_block(*cell)
    if block_id not in BED_BLOCK_IDS:
        return None
    facing = int(world.get_rotation(*cell)) & 3
    dx, _, dz = horizontal_facing_vector(facing)
    foot = cell if block_id in BED_FOOT_BLOCK_IDS else (
        cell[0] - dx, cell[1], cell[2] - dz
    )
    head = (foot[0] + dx, foot[1], foot[2] + dz)
    foot_id = world.get_block(*foot)
    if (
        foot_id not in _BED_HEAD_FOR_FOOT
        or world.get_block(*head) != _BED_HEAD_FOR_FOOT[foot_id]
        or int(world.get_rotation(*foot)) & 3 != facing
        or int(world.get_rotation(*head)) & 3 != facing
    ):
        return None
    for x, y, z in (foot, head):
        above = world.get_block(x, y + 1, z)
        if (
            not is_solid_block(world.get_block(x, y - 1, z))
            or is_solid_block(above)
            or above in (WATER, LAVA)
        ):
            return None
    return VillagerBed(foot, head, facing)


def _villager_closed_door(world: object, cell: BedCell) -> BedCell | None:
    block = world.get_block(*cell)
    if block not in CLOSED_DOOR_BLOCK_IDS:
        return None
    x, y, z = cell
    if block == OAK_DOOR_TOP:
        y -= 1
    if (
        world.get_block(x, y, z) == OAK_DOOR
        and world.get_block(x, y + 1, z) == OAK_DOOR_TOP
        and int(world.get_rotation(x, y, z)) & 3
        == int(world.get_rotation(x, y + 1, z)) & 3
    ):
        return x, y, z
    return None


def _villager_walkable(world: object, cell: BedCell) -> bool:
    x, y, z = cell
    # A missing chunk has no supporting floor, so paths cannot extend into
    # unstreamed terrain. Avoid beds, fluids and incomplete door pairs.
    support = world.get_block(x, y - 1, z)
    if not is_solid_block(support) or support in BED_BLOCK_IDS:
        return False
    for test in ((x, y, z), (x, y + 1, z)):
        block = world.get_block(*test)
        if block in (WATER, LAVA):
            return False
        if is_solid_block(block) and _villager_closed_door(world, test) is None:
            return False
    return True


def _bed_route(
    world: object,
    position: tuple[float, float, float],
    occupied: set[BedCell],
    *,
    radius: int,
    max_nodes: int,
) -> tuple[VillagerBed, list[BedCell]] | None:
    """Bounded four-neighbour BFS; a bed is claimed only via a walkable route."""

    x, raw_y, z = (math.floor(value) for value in position)
    start = next(((x, y, z) for y in (raw_y, raw_y + 1, raw_y - 1)
                  if _villager_walkable(world, (x, y, z))), None)
    if start is None:
        return None
    frontier = deque((start,))
    parents: dict[BedCell, BedCell | None] = {start: None}
    visited = 0
    while frontier and visited < max_nodes:
        cell = frontier.popleft()
        visited += 1
        cx, cy, cz = cell
        for dx, dz in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            bed = villager_bed_at(world, (cx + dx, cy, cz + dz))
            if bed is not None and bed.foot not in occupied:
                route = [cell]
                while parents[route[-1]] is not None:
                    route.append(parents[route[-1]])
                route.reverse()
                return bed, route
            nx, nz = cx + dx, cz + dz
            if abs(nx - start[0]) + abs(nz - start[2]) > radius:
                continue
            for ny in (cy, cy + 1, cy - 1):
                neighbour = (nx, ny, nz)
                if neighbour in parents:
                    break
                if abs(ny - start[1]) > 5 or not _villager_walkable(world, neighbour):
                    continue
                # A one-block step must also clear the upper leading edge.
                if ny > cy and is_solid_block(world.get_block(cx, cy + 2, cz)):
                    continue
                parents[neighbour] = cell
                frontier.append(neighbour)
                break
    return None


@dataclass(slots=True)
class _BedClaim:
    bed: VillagerBed
    route: list[BedCell]
    wake_position: tuple[float, float, float]
    sleeping: bool = False


class VillagerSleepCoordinator:
    """Transient bed ownership; no save writes or renderer dependencies.

    Searches are staggered and bounded. Two villagers cannot claim one bed;
    death, unloaded beds, broken routes, morning and dimension changes release
    claims. Wooden doors are included only when their complete pair can open.
    """

    def __init__(self, *, radius: int = 32, max_nodes: int = 1800) -> None:
        self.radius = max(1, int(radius))
        self.max_nodes = max(1, int(max_nodes))
        self.claims: dict[str, _BedClaim] = {}
        self._retry: dict[str, float] = {}

    def clear(self) -> None:
        self.claims.clear()
        self._retry.clear()

    def update(
        self, participants: Iterable[VillagerPresence], dt: float,
        *, world: object, is_night: bool,
    ) -> dict[str, VillagerSleepPlan]:
        present = {p.villager_id: p for p in participants
                   if p.available and p.dimension == "overworld"}
        if not is_night or getattr(world, "dimension", "overworld") != "overworld":
            self.clear()
            return {}
        for key in tuple(self.claims):
            claim = self.claims[key]
            if key not in present or villager_bed_at(world, claim.bed.foot) != claim.bed:
                del self.claims[key]
        elapsed = max(0.0, min(1.0, float(dt)))
        self._retry = {key: max(0.0, delay - elapsed)
                       for key, delay in self._retry.items() if key in present}
        occupied = {claim.bed.foot for claim in self.claims.values()}
        search_budget = 1
        plans = {}
        for key, participant in sorted(present.items()):
            claim = self.claims.get(key)
            if claim is None:
                if search_budget <= 0 or self._retry.get(key, 0.0) > 0.0:
                    continue
                search_budget -= 1
                self._retry[key] = 4.0
                found = _bed_route(world, participant.position, occupied,
                                   radius=self.radius, max_nodes=self.max_nodes)
                if found is None:
                    continue
                bed, route = found
                last = route[-1]
                claim = _BedClaim(bed, route, (last[0] + 0.5, float(last[1]), last[2] + 0.5))
                self.claims[key] = claim
                occupied.add(bed.foot)
            if not claim.sleeping:
                if any(not _villager_walkable(world, node) for node in claim.route[:2]):
                    del self.claims[key]
                    continue
                while claim.route:
                    cell = claim.route[0]
                    target = (cell[0] + 0.5, float(cell[1]), cell[2] + 0.5)
                    if math.dist(participant.position, target) > 0.16:
                        break
                    claim.route.pop(0)
                if not claim.route:
                    claim.sleeping = True
            if claim.sleeping:
                target = claim.bed.sleep_position
            else:
                cell = claim.route[0]
                target = (cell[0] + 0.5, float(cell[1]), cell[2] + 0.5)
            plans[key] = VillagerSleepPlan(claim.bed,
                                          "sleeping" if claim.sleeping else "walking",
                                          target, claim.wake_position)
        return plans


def wake_villager(state: object) -> None:
    """Reset a lying pose before ordinary AI, slot reuse or dimension parking."""

    if getattr(state, "villager_sleeping", False):
        wake = getattr(state, "villager_sleep_wake_position", None)
        if wake is not None:
            state.entity.position = wake
            state.target_feet_y = wake[1]
        state.entity.rotation_x = 0.0
        state.entity.rotation_z = 0.0
    state.villager_sleeping = False
    state.villager_sleep_walking = False
    state.villager_sleep_wake_position = None


def update_villager_sleep(manager: object, dt: float) -> None:
    """Prepare the shared plans once per runtime update, after lifecycle checks."""

    coordinator = getattr(manager, "_villager_sleep_coordinator", None)
    if coordinator is None:
        coordinator = VillagerSleepCoordinator()
        manager._villager_sleep_coordinator = coordinator
    revision = getattr(manager.world, "dimension_revision", 0)
    if getattr(manager, "_villager_sleep_revision", revision) != revision:
        coordinator.clear()
    manager._villager_sleep_revision = revision
    participants = []
    for state in manager.mobs:
        if state.blueprint.key != "villager":
            continue
        profile = manager.villager_profile(state)
        if profile is None:
            continue
        entity = state.entity
        participants.append(VillagerPresence(
            profile.villager_id, profile.profession.key, profile.dimension,
            profile.village_home, (float(entity.x), float(entity.y), float(entity.z)),
            available=bool(entity.enabled and state.health > 0
                           and not state.death_started and state.pending_dimension is None
                           and state.resident_dimension == manager.world.dimension
                           and not state.burning and state.anger_remaining <= 0),
        ))
    # Atmosphere adds 0.06 to the world brightness supplied to the mob manager;
    # this is the same dark-night cutoff used by the player bed interaction.
    night = manager.world.dimension == "overworld" and manager.world_brightness <= 0.41
    plans = coordinator.update(participants, dt, world=manager.world, is_night=night)
    manager._villager_sleep_plans = plans
    for state in manager.mobs:
        if state.blueprint.key != "villager":
            continue
        profile = state.villager_data
        if profile is None or profile.villager_id not in plans:
            wake_villager(state)


def step_villager_sleep(manager: object, state: object, dt: float) -> bool:
    """Move along a validated route or hold a sleeping pose instead of roaming."""

    if state.blueprint.key != "villager" or state.villager_data is None:
        return False
    plan = getattr(manager, "_villager_sleep_plans", {}).get(state.villager_data.villager_id)
    if plan is None or state.death_started or state.health <= 0 or state.burning:
        wake_villager(state)
        return False
    entity = state.entity
    state.villager_sleep_wake_position = plan.wake_position
    state.villager_sleeping = plan.phase == "sleeping"
    state.villager_sleep_walking = plan.phase == "walking"
    state.moving = False
    if state.villager_sleeping:
        entity.position = plan.target_position
        # Ursina uses y-up-left: pitch -90 turns the face toward the sky;
        # the additional half-turn then puts the head toward the bed pillow.
        entity.rotation_x = -90.0
        entity.rotation_y = float((plan.bed.facing * 90 + 180) % 360)
        entity.rotation_z = 0.0
        state.walk_amount = 0.0
        state.target_feet_y = plan.target_position[1]
    else:
        cell = tuple(math.floor(value) for value in plan.target_position)
        door = _villager_closed_door(manager.world, cell)
        if door is not None:
            x, y, z = door
            facing = int(manager.world.get_rotation(x, y, z)) & 3
            manager.world.set_blocks(((x, y, z, OAK_DOOR_OPEN, facing),
                                      (x, y + 1, z, OAK_DOOR_TOP_OPEN, facing)))
            if _villager_closed_door(manager.world, cell) is not None:
                return True
        dx = plan.target_position[0] - float(entity.x)
        dz = plan.target_position[2] - float(entity.z)
        horizontal = math.hypot(dx, dz)
        travelled = min(horizontal, max(0.0, float(dt)) * max(0.8, float(state.blueprint.speed)))
        if horizontal > 1.0e-6:
            entity.rotation_y = math.degrees(math.atan2(dx, dz)) % 360.0
            entity.x += dx / horizontal * travelled
            entity.z += dz / horizontal * travelled
        entity.rotation_x = 0.0
        entity.rotation_z = 0.0
        state.desired_yaw = float(entity.rotation_y)
        state.target_feet_y = plan.target_position[1]
        entity.y += (state.target_feet_y - float(entity.y)) * min(1.0, max(0.0, float(dt)) * 9.0)
        state.walk_phase = (state.walk_phase + travelled * 4.0) % 1048576.0
        state.walk_amount = min(0.8, float(state.blueprint.speed) / 5.0) if travelled > 0 else 0.0
    entity.set_shader_input("mob_walk_phase", float(state.walk_phase))
    entity.set_shader_input("mob_walk_amount", float(state.walk_amount))
    return True


__all__ = (
    "ConversationCoordinator",
    "ConversationEvent",
    "ConversationState",
    "DialogueUtterance",
    "PROFESSIONS",
    "PROFESSION_DIALOGUE",
    "PROFESSION_ORDER",
    "TRADE_OFFERS",
    "TradeAtomicityError",
    "TradeCode",
    "TradeInventory",
    "TradeItem",
    "TradeLedger",
    "TradeOffer",
    "TradePlan",
    "TradeResult",
    "VillagerPresence",
    "VillagerProfession",
    "VillagerProfile",
    "VillagerBed",
    "VillagerSleepCoordinator",
    "VillagerSleepPlan",
    "assign_villager_profile",
    "commit_trade",
    "dialogue_for_pair",
    "execute_trade",
    "offers_for_profession",
    "plan_trade",
    "profession_by_key",
    "trade_offer_by_key",
    "validate_trade_catalog",
    "villager_identity",
    "villager_bed_at",
    "update_villager_sleep",
    "step_villager_sleep",
    "wake_villager",
)
