"""Piglin barter transactions and drops from their actual worn equipment.

This module has no renderer dependency. The mob manager owns each transaction,
freezes it while that dimension is parked, and emits its completed stack as a
world pickup. The inventory is charged only when a transaction can start.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Iterable

from block_types import BLACKSTONE, GRAVEL, OBSIDIAN, SOUL_SAND
from loot import ITEM_DEFINITIONS, ItemStack, PlayerInventory, block_item_key


PIGLIN_BARTER_SECONDS = 6.0
PIGLIN_GOLD_DROP_CHANCE = 0.085


@dataclass(frozen=True, slots=True)
class BarterOffer:
    item: str
    minimum: int
    maximum: int
    weight: int


# Use the barter materials that already have usable inventory items and local
# textures. One ingot buys exactly one weighted stack, including when the
# player's inventory is full; completion is a tangible pickup in the world.
PIGLIN_BARTER_OFFERS = (
    BarterOffer("ender_pearl", 2, 4, 10),
    BarterOffer("iron_nugget", 10, 36, 10),
    BarterOffer("string", 3, 9, 20),
    BarterOffer("leather", 2, 4, 40),
    BarterOffer("nether_brick", 2, 8, 40),
    BarterOffer(block_item_key(OBSIDIAN), 1, 1, 40),
    BarterOffer(block_item_key(GRAVEL), 8, 16, 40),
    BarterOffer(block_item_key(BLACKSTONE), 8, 16, 40),
    BarterOffer(block_item_key(SOUL_SAND), 2, 8, 40),
)
PIGLIN_BARTER_TOTAL_WEIGHT = sum(offer.weight for offer in PIGLIN_BARTER_OFFERS)


def roll_piglin_barter(rng: random.Random) -> ItemStack:
    """Roll a single supported barter stack with explicit inclusive counts."""

    choice = rng.randrange(PIGLIN_BARTER_TOTAL_WEIGHT)
    for offer in PIGLIN_BARTER_OFFERS:
        if choice < offer.weight:
            return ItemStack(offer.item, rng.randint(offer.minimum, offer.maximum))
        choice -= offer.weight
    raise ValueError("Piglin barter random draw was outside the loot table")


@dataclass(slots=True)
class PiglinBarter:
    remaining: float = 0.0
    reward: ItemStack | None = None
    dimension: str = ""

    @property
    def active(self) -> bool:
        return self.reward is not None

    def start(
        self,
        inventory: PlayerInventory,
        slot: int,
        *,
        species: str,
        hostile: bool,
        alive: bool,
        dimension: str,
        rng: random.Random,
        adult: bool = True,
    ) -> bool:
        """Accept one selected ingot once; reject without touching inventory.

        The reward is prepared before extracting the ingot, so a failed loot
        roll cannot charge the player for a transaction that never started.
        """

        if self.active or species != "piglin" or hostile or not alive or not adult:
            return False
        try:
            selected = inventory.slot(slot)
        except (IndexError, TypeError, ValueError):
            return False
        if selected is None or selected.item != "gold_ingot":
            return False
        reward = roll_piglin_barter(rng)
        if inventory.extract_slot(slot, 1) is None:
            return False
        self.reward = reward
        self.remaining = PIGLIN_BARTER_SECONDS
        self.dimension = str(dimension)
        return True

    def tick(
        self,
        dt: float,
        *,
        species: str,
        alive: bool,
        dimension: str,
        hostile: bool = False,
    ) -> ItemStack | None:
        """Take the completed reward once; combat/death/conversion cancel it.

        Visiting another dimension parks the transaction without completing it
        remotely. Negative and non-finite frame times cannot complete or extend
        an active transaction.
        """

        if not self.active:
            return None
        if species != "piglin" or not alive or hostile:
            self.cancel()
            return None
        if str(dimension) != self.dimension:
            return None
        elapsed = float(dt)
        if not math.isfinite(elapsed) or elapsed <= 0.0:
            return None
        self.remaining = max(0.0, self.remaining - elapsed)
        if self.remaining > 1e-9:
            return None
        reward = self.reward
        self.cancel()
        return reward

    def cancel(self) -> None:
        """Discard the accepted trade after interruption; never refund twice."""

        self.remaining = 0.0
        self.reward = None
        self.dimension = ""


def _is_gold_armor(item: str) -> bool:
    definition = ITEM_DEFINITIONS.get(item)
    return bool(item.startswith("golden_") and definition is not None
                and definition.armor_slot and definition.damageable)


def worn_piglin_gold_items(equipment: Iterable[object]) -> tuple[str, ...]:
    """Snapshot only live, visible gold armor attachments before mob reset."""

    result = []
    for entity in equipment:
        item = str(getattr(entity, "equipment_item", ""))
        empty = getattr(entity, "is_empty", None)
        if (not _is_gold_armor(item) or item in result
                or not getattr(entity, "enabled", True)
                or (callable(empty) and empty())):
            continue
        result.append(item)
    return tuple(result)


def piglin_gold_equipment_drops(
    worn_items: Iterable[str], rng: random.Random,
) -> tuple[ItemStack, ...]:
    """Roll each actually worn gold piece at 8.5%, with usable worn durability.

    The held sword or crossbow is not a worn armor piece. No armor is inferred
    from the species, and a repeated attachment cannot create duplicate drops.
    """

    result = []
    seen = set()
    for value in worn_items:
        item = str(value)
        if item in seen or not _is_gold_armor(item):
            continue
        seen.add(item)
        if rng.random() >= PIGLIN_GOLD_DROP_CHANCE:
            continue
        maximum = ITEM_DEFINITIONS[item].max_durability
        damage = rng.randint(max(1, math.ceil(maximum * 0.35)), maximum - 1)
        result.append(ItemStack(item, damage=damage))
    return tuple(result)
