"""Graphics-free villager injury, forgiveness and trade-price rules.

Timers use simulated play time supplied by the mob manager.  A snapshot keeps
the remaining timers, so unloading a villager or reloading a save cannot clear
an injury or penalty, and time outside the game does not advance either.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math


MAX_GRUDGE = 4
FORGIVE_INTERVAL = 60.0
REGEN_DELAY = 10.0
REGEN_INTERVAL = 2.0
REGEN_AMOUNT = 1.0
MAX_HEALTH = 1024.0
MAX_REPUTATION_RECORDS = 4096
_SNAPSHOT_FIELDS = frozenset({
    "health", "max_health", "grudge", "forgive_remaining", "regen_delay",
    "regen_elapsed",
})


def _number(value: object, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Villager {name} must be a finite number")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"Villager {name} must be a finite number") from exc
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError(f"Villager {name} is outside its valid range")
    return number


def _integer(value: object, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"Villager {name} must be an integer from {low} to {high}")
    return value


def price_cost_count(base_count: int, grudge: int, stack_limit: int) -> int:
    """Charge 25% extra per grudge level, rounded up to a legal item stack."""
    limit = _integer(stack_limit, "stack limit", 1, 2**31 - 1)
    base = _integer(base_count, "base price", 1, limit)
    level = _integer(grudge, "grudge", 0, MAX_GRUDGE)
    # Integer arithmetic avoids imprecise rounding and leaves neutral prices
    # exactly unchanged, including one-item equipment trades.
    return min(limit, (base * (4 + level) + 3) // 4)


@dataclass(slots=True)
class VillagerReputationRecord:
    health: float = 20.0
    max_health: float = 20.0
    grudge: int = 0
    forgive_remaining: float = 0.0
    regen_delay: float = 0.0
    regen_elapsed: float = 0.0

    def __post_init__(self) -> None:
        self.max_health = _number(self.max_health, "maximum health", 1.0, MAX_HEALTH)
        self.health = _number(self.health, "health", 0.0, self.max_health)
        self.grudge = _integer(self.grudge, "grudge", 0, MAX_GRUDGE)
        self.forgive_remaining = _number(
            self.forgive_remaining, "forgiveness timer", 0.0, FORGIVE_INTERVAL
        )
        self.regen_delay = _number(self.regen_delay, "regeneration delay", 0.0, REGEN_DELAY)
        self.regen_elapsed = _number(
            self.regen_elapsed, "regeneration progress", 0.0, REGEN_INTERVAL
        )
        if self.regen_elapsed >= REGEN_INTERVAL:
            raise ValueError("Villager regeneration progress must be below one interval")
        if bool(self.grudge) != bool(self.forgive_remaining):
            raise ValueError("Villager forgiveness timer must match its grudge")
        if self.regen_delay and self.regen_elapsed:
            raise ValueError("Villager regeneration cannot progress during its delay")

    @property
    def is_restored(self) -> bool:
        """A healthy, forgiven villager no longer needs a persisted record."""
        return self.health >= self.max_health and self.grudge == 0

    def hurt(
        self, actual_health: float, max_health: float, player_caused: bool = False
    ) -> None:
        """Record a successful damaging hit using the runtime's post-hit HP."""
        maximum = _number(max_health, "maximum health", 1.0, MAX_HEALTH)
        health = _number(actual_health, "health", 0.0, maximum)
        if not isinstance(player_caused, bool):
            raise ValueError("Villager player-caused damage flag must be a boolean")
        self.max_health = maximum
        self.health = health
        self.regen_delay = REGEN_DELAY
        self.regen_elapsed = 0.0
        if player_caused:
            self.grudge = min(MAX_GRUDGE, self.grudge + 1)
            self.forgive_remaining = FORGIVE_INTERVAL

    def advance(self, dt: float) -> float:
        """Advance peace and healing timers; return the health restored."""
        if isinstance(dt, bool) or not isinstance(dt, (int, float)):
            return 0.0
        try:
            elapsed = float(dt)
        except (OverflowError, ValueError):
            return 0.0
        if not math.isfinite(elapsed) or elapsed <= 0.0:
            return 0.0
        # This duration completely restores even the largest valid record.
        # Bounding the arithmetic also handles very large finite frame deltas.
        elapsed = min(elapsed, max(
            MAX_GRUDGE * FORGIVE_INTERVAL,
            REGEN_DELAY + MAX_HEALTH / REGEN_AMOUNT * REGEN_INTERVAL,
        ))
        peace = elapsed
        while self.grudge and peace >= self.forgive_remaining:
            peace -= self.forgive_remaining
            self.grudge -= 1
            self.forgive_remaining = FORGIVE_INTERVAL if self.grudge else 0.0
        if self.grudge:
            self.forgive_remaining -= peace

        before = self.health
        waiting = min(elapsed, self.regen_delay)
        self.regen_delay -= waiting
        healing_time = elapsed - waiting
        if self.health <= 0.0 or self.health >= self.max_health:
            self.regen_elapsed = 0.0
            return 0.0
        if healing_time > 0.0:
            self.regen_elapsed += healing_time
            pulses = int(self.regen_elapsed // REGEN_INTERVAL)
            self.regen_elapsed -= pulses * REGEN_INTERVAL
            self.health = min(self.max_health, self.health + pulses * REGEN_AMOUNT)
            if self.health >= self.max_health:
                self.regen_elapsed = 0.0
        return self.health - before

    def snapshot(self) -> dict[str, float | int]:
        """Return detached, validated scalar data for the survival save codec."""
        self.__post_init__()
        return {name: getattr(self, name) for name in sorted(_SNAPSHOT_FIELDS)}

    @classmethod
    def from_snapshot(cls, value: object) -> "VillagerReputationRecord":
        if not isinstance(value, Mapping) or set(value) != _SNAPSHOT_FIELDS:
            raise ValueError("Villager reputation record contains unexpected fields")
        return cls(**dict(value))
