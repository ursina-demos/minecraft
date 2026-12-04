"""Runtime bridge between mob fire state and attached flame entities.

``MobManager`` deliberately exposes a tiny callback surface instead of owning
render effects.  :class:`MobBurningVisualManager` implements that surface and
keeps one :class:`burning_visuals.MobBurningVisual` attached to each burning
mob.  Disabled, dead, extinguished, or dimension-parked mobs are removed
immediately so pooled mob entities never retain an effect from an earlier use.

The adapter contains no game-state decisions: callers remain authoritative for
whether a mob is burning.  Render construction and disposal are best-effort so
a missing texture, a headless runtime, or an already-destroyed Entity cannot
interrupt combat or world streaming.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import math
from typing import Callable, Final

from burning_visuals import DEFAULT_FIRE_FRAMES_PER_SECOND, MobBurningVisual


_DEFAULT_MOB_HEIGHT: Final[float] = 1.8
_DEFAULT_MOB_WIDTH: Final[float] = 0.82


@dataclass(slots=True)
class _MobVisualEntry:
    state: object
    entity: object
    visual: MobBurningVisual


def _entity_for(state_or_entity: object | None) -> object | None:
    """Resolve either a MobState-like object or an Entity-like object."""

    if state_or_entity is None:
        return None
    entity = getattr(state_or_entity, "entity", None)
    return entity if entity is not None else state_or_entity


def _finite_positive(value: object, fallback: float) -> float:
    try:
        candidate = float(value)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(candidate) or candidate <= 0.0:
        return fallback
    return candidate


def _visual_size(state: object) -> tuple[float, float]:
    """Estimate flame height/width from a blueprint without importing mobs."""

    blueprint = getattr(state, "blueprint", None)
    parts = getattr(blueprint, "parts", ())
    minimum_y = math.inf
    maximum_y = -math.inf
    maximum_radius = 0.0
    for part in parts:
        center = getattr(part, "center", None)
        size = getattr(part, "size", None)
        if center is None or size is None:
            continue
        try:
            center_x, center_y, center_z = map(float, center)
            size_x, size_y, size_z = map(float, size)
        except (TypeError, ValueError):
            continue
        if not all(
            math.isfinite(value)
            for value in (center_x, center_y, center_z, size_x, size_y, size_z)
        ):
            continue
        minimum_y = min(minimum_y, center_y - abs(size_y) * 0.5)
        maximum_y = max(maximum_y, center_y + abs(size_y) * 0.5)
        maximum_radius = max(
            maximum_radius,
            abs(center_x) + abs(size_x) * 0.5,
            abs(center_z) + abs(size_z) * 0.5,
        )

    if maximum_y > minimum_y and maximum_radius > 0.0:
        height = max(0.45, maximum_y - min(0.0, minimum_y))
        width = max(0.35, maximum_radius * 2.0)
        return height, width

    eye_height = _finite_positive(
        getattr(blueprint, "eye_height", None),
        _DEFAULT_MOB_HEIGHT * 0.70,
    )
    return max(0.6, eye_height * 1.35), max(0.35, eye_height * 0.65)


def _state_is_live(entry: _MobVisualEntry) -> bool:
    """Return whether a retained effect still belongs to a live visible mob."""

    state = entry.state
    entity = entry.entity
    if _entity_for(state) is not entity:
        return False
    if not bool(getattr(entity, "enabled", True)):
        return False
    if bool(getattr(state, "death_started", False)):
        return False
    health = getattr(state, "health", None)
    if health is not None:
        try:
            if float(health) <= 0.0:
                return False
        except (TypeError, ValueError):
            pass
    return True


class MobBurningVisualManager:
    """Own animated flame visuals for the active burning-mob set.

    Pass an instance directly to ``MobManager.set_burning_visuals(manager)``.
    The manager can also be driven explicitly through ``set_burning``.  The
    optional ``visual_factory`` makes the adapter straightforward to test and
    lets alternate renderers provide a compatible visual implementation.
    """

    def __init__(
        self,
        *,
        texture_paths: Mapping[str, object] | Iterable[object] | object | None = None,
        frames_per_second: float = DEFAULT_FIRE_FRAMES_PER_SECOND,
        visual_factory: Callable[..., MobBurningVisual] = MobBurningVisual,
    ) -> None:
        rate = float(frames_per_second)
        if not math.isfinite(rate) or rate <= 0.0:
            raise ValueError("Mob fire animation frame rate must be positive and finite")
        if not callable(visual_factory):
            raise TypeError("Mob fire visual_factory must be callable")
        self.texture_paths = texture_paths
        self.frames_per_second = rate
        self.visual_factory = visual_factory
        # Entity identity, rather than MobState hashing, is stable across the
        # pooled-state dataclass and maps exactly to the render parent.
        self._entries: dict[int, _MobVisualEntry] = {}
        self.last_error: Exception | None = None
        self._disposed = False

    @property
    def active_count(self) -> int:
        return len(self._entries)

    @property
    def visuals(self) -> dict[int, MobBurningVisual]:
        """Snapshot keyed by ``id(mob_entity)`` for diagnostics/tests."""

        return {key: entry.visual for key, entry in self._entries.items()}

    @property
    def disposed(self) -> bool:
        return self._disposed

    def __len__(self) -> int:
        return self.active_count

    @staticmethod
    def key_for(state_or_entity: object | None) -> int | None:
        entity = _entity_for(state_or_entity)
        return None if entity is None else id(entity)

    def get_visual(self, state_or_entity: object | None) -> MobBurningVisual | None:
        entity = _entity_for(state_or_entity)
        if entity is None:
            return None
        entry = self._entries.get(id(entity))
        if entry is None or entry.entity is not entity:
            return None
        return entry.visual

    def set_mob_burning(
        self,
        state: object,
        active: bool,
    ) -> MobBurningVisual | None:
        """Create/reuse or release the flame visual for ``state``.

        This method is intentionally exception-safe at the render boundary.
        A construction failure is exposed through ``last_error`` and simply
        leaves the mob using MobManager's built-in shader fire indication.
        """

        if not active:
            self.remove(state)
            return None
        if self._disposed:
            return None

        entity = _entity_for(state)
        if entity is None or not bool(getattr(entity, "enabled", True)):
            return None
        if bool(getattr(state, "death_started", False)):
            return None
        health = getattr(state, "health", None)
        try:
            if health is not None and float(health) <= 0.0:
                return None
        except (TypeError, ValueError):
            pass

        key = id(entity)
        entry = self._entries.get(key)
        if entry is not None and entry.entity is entity:
            entry.state = state
            try:
                entry.visual.enable()
            except Exception as error:
                self.last_error = error
                self.remove(entity)
                return None
            return entry.visual
        if entry is not None:
            # Guard against the theoretical reuse of an object id after a stale
            # render parent has been collected.
            self._release_key(key)

        height, width = _visual_size(state)
        try:
            visual = self.visual_factory(
                entity,
                texture_paths=self.texture_paths,
                height=height,
                width=width,
                frames_per_second=self.frames_per_second,
                enabled=True,
            )
        except Exception as error:
            self.last_error = error
            return None
        self.last_error = None
        self._entries[key] = _MobVisualEntry(
            state=state,
            entity=entity,
            visual=visual,
        )
        return visual

    # MobManager accepts either spelling, and the alias is also convenient for
    # non-mob callers that already know which Entity owns the state.
    set_burning = set_mob_burning

    def update(self, delta_seconds: float) -> int:
        """Advance live effects, prune parked/dead mobs, and return the count."""

        raw_delta = float(delta_seconds)
        if not math.isfinite(raw_delta):
            raise ValueError("Mob fire animation delta must be finite")
        if self._disposed:
            return 0

        for key, entry in tuple(self._entries.items()):
            if not _state_is_live(entry):
                self._release_key(key)
                continue
            try:
                entry.visual.update(max(0.0, raw_delta))
            except Exception as error:
                # An individual render effect must never poison the remaining
                # mobs or their gameplay update.
                self.last_error = error
                self._release_key(key)
        return self.active_count

    def remove(self, state_or_entity: object | None) -> bool:
        """Release one effect by MobState or Entity identity."""

        entity = _entity_for(state_or_entity)
        if entity is None:
            return False
        key = id(entity)
        entry = self._entries.get(key)
        if entry is None or entry.entity is not entity:
            return False
        self._release_key(key)
        return True

    def _release_key(self, key: int) -> None:
        entry = self._entries.pop(key, None)
        if entry is None:
            return
        try:
            entry.visual.dispose()
        except Exception as error:
            self.last_error = error

    def clear(self) -> None:
        """Release every effect, including effects parked by a dimension swap."""

        for key in tuple(self._entries):
            self._release_key(key)

    def dispose(self) -> None:
        if self._disposed:
            return
        self.clear()
        self._disposed = True


# Concise aliases for integration sites that treat this as a general adapter.
MobBurningVisualAdapter = MobBurningVisualManager
MobVisualManager = MobBurningVisualManager


__all__ = (
    "MobBurningVisualAdapter",
    "MobBurningVisualManager",
    "MobVisualManager",
)
