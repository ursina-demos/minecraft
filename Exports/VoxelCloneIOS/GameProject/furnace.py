"""Timed furnace inventory bookkeeping without any rendering dependencies.

The three slots own real item stacks. Fuel starts burning only when a recipe
can produce an item, and a completed recipe moves its input into the output
slot atomically. Persistent stations retain ownership while their interface is
closed; the caller returns these stacks only when the owning furnace is removed.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

from loot import (
    CraftingRecipe,
    ItemStack,
    furnace_fuel_remainder,
    furnace_fuel_seconds,
    furnace_recipe_for_input,
    item_stack_limit,
)


COOK_SECONDS = 10.0
_TIME_EPSILON = 1.0e-9


def _stack_kind(stack: ItemStack | None) -> tuple[str, int] | None:
    return (stack.item, stack.damage) if stack is not None else None


def _time_remaining(value: float) -> float:
    # Sub-nanosecond subtraction noise must not start another piece of fuel at
    # an otherwise exact frame boundary (for example 4800 frames at 60 Hz).
    return value if value > _TIME_EPSILON else 0.0


@dataclass(slots=True)
class FurnaceState:
    input: ItemStack | None = None
    fuel: ItemStack | None = None
    output: ItemStack | None = None
    burn_remaining: float = 0.0
    burn_total: float = 0.0
    cook_elapsed: float = 0.0

    def __setattr__(self, name: str, value: object) -> None:
        # Slot widgets assign stacks directly. Keep the progress arrow in sync
        # immediately, while allowing the same input stack to be replenished.
        if name == "input" and hasattr(self, "cook_elapsed"):
            if _stack_kind(self.input) != _stack_kind(value):
                object.__setattr__(self, "cook_elapsed", 0.0)
        object.__setattr__(self, name, value)

    @property
    def cook_fraction(self) -> float:
        return max(0.0, min(1.0, self.cook_elapsed / COOK_SECONDS))

    @property
    def burn_fraction(self) -> float:
        if self.burn_total <= 0.0:
            return 0.0
        return max(0.0, min(1.0, self.burn_remaining / self.burn_total))

    def _can_smelt(self, recipe: CraftingRecipe | None) -> bool:
        if recipe is None or self.input is None:
            return False
        ingredient = recipe.ingredients[0]
        if (
            self.input.item not in ingredient.items
            or self.input.count < ingredient.count
        ):
            return False
        result = recipe.output
        if self.output is None:
            return result.count <= item_stack_limit(result.item)
        return (
            _stack_kind(self.output) == _stack_kind(result)
            and self.output.count + result.count <= item_stack_limit(result.item)
        )

    def _ignite(self) -> bool:
        if self.fuel is None:
            return False
        duration = float(furnace_fuel_seconds(self.fuel.item))
        if not math.isfinite(duration) or duration <= 0.0:
            return False
        remainder = furnace_fuel_remainder(self.fuel.item)
        if self.fuel.count == 1:
            next_fuel = remainder
        else:
            next_fuel = self.fuel.with_count(self.fuel.count - 1)
            if remainder is not None:
                # A container must remain in its slot. Refuse malformed
                # overstacked buckets instead of losing a bucket or its fuel.
                if _stack_kind(next_fuel) != _stack_kind(remainder):
                    return False
                count = next_fuel.count + remainder.count
                if count > item_stack_limit(next_fuel.item):
                    return False
                next_fuel = next_fuel.with_count(count)
        self.fuel = next_fuel
        self.burn_remaining = duration
        self.burn_total = duration
        return True

    def _complete(self, recipe: CraftingRecipe) -> None:
        result = recipe.output
        remaining = self.input.count - recipe.ingredients[0].count
        self.input = self.input.with_count(remaining) if remaining else None
        self.output = (
            self.output.with_count(self.output.count + result.count)
            if self.output is not None else result
        )
        self.cook_elapsed = 0.0

    def tick(self, dt: float) -> bool:
        """Advance by elapsed seconds and report whether furnace state changed.

        Event-sized steps preserve all smelting and fuel boundaries even when
        a caller supplies several seconds at once. Burning fuel continues to
        expire while an input is absent or the output is blocked.
        """

        seconds = float(dt)
        if not math.isfinite(seconds) or seconds < 0.0:
            raise ValueError("Furnace elapsed time must be finite and nonnegative")
        if seconds == 0.0:
            return False
        before = (
            self.input, self.fuel, self.output, self.burn_remaining,
            self.burn_total, self.cook_elapsed,
        )
        while seconds > 0.0:
            recipe = (
                furnace_recipe_for_input(self.input.item)
                if self.input is not None else None
            )
            can_smelt = self._can_smelt(recipe)
            if self.burn_remaining <= _TIME_EPSILON:
                self.burn_remaining = 0.0
                if not can_smelt or not self._ignite():
                    self.cook_elapsed = max(0.0, self.cook_elapsed - 2.0 * seconds)
                    break

            if not can_smelt:
                self.cook_elapsed = 0.0
                elapsed = min(seconds, self.burn_remaining)
                self.burn_remaining = _time_remaining(self.burn_remaining - elapsed)
                seconds = _time_remaining(seconds - elapsed)
                continue

            elapsed = min(
                seconds, self.burn_remaining,
                max(0.0, COOK_SECONDS - self.cook_elapsed),
            )
            self.burn_remaining = _time_remaining(self.burn_remaining - elapsed)
            self.cook_elapsed += elapsed
            seconds = _time_remaining(seconds - elapsed)
            if self.cook_elapsed >= COOK_SECONDS - _TIME_EPSILON:
                self._complete(recipe)

        after = (
            self.input, self.fuel, self.output, self.burn_remaining,
            self.burn_total, self.cook_elapsed,
        )
        return before != after
