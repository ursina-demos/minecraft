"""Pure state helpers for paired doors, beds, and local block lighting.

The voxel runtime stores blocks and renders chunks elsewhere.  This module keeps
the rules that need to be shared by interaction, persistence, collision, and
rendering independent from Ursina, so each of those systems can use one
deterministic interpretation of a two-cell object or a nearby light source.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from enum import Enum
import math
from typing import Final, Literal

from block_types import (
    GLOWSTONE,
    JACK_O_LANTERN,
    LAMP_BLOCK,
    VILLAGE_TORCH,
    VILLAGE_WALL_TORCH,
)


BlockPosition = tuple[int, int, int]
WorldPosition = tuple[float, float, float]
RGB = tuple[float, float, float]
BlockGetter = Callable[[int, int, int], int]
PositionPredicate = Callable[[BlockPosition], bool]
DoorSoundHook = Callable[[str, BlockPosition], None]
DoorHinge = Literal["left", "right"]

DOOR_OPEN_SOUND: Final[str] = "block.wooden_door.open"
DOOR_CLOSE_SOUND: Final[str] = "block.wooden_door.close"
DEFAULT_DOOR_ANIMATION_SECONDS: Final[float] = 0.22
MORNING_DAY_FRACTION: Final[float] = 0.25

# Village template rotations encode south/east/north/west as 0/1/2/3.
_FACING_VECTORS: Final[tuple[BlockPosition, ...]] = (
    (0, 0, 1),
    (1, 0, 0),
    (0, 0, -1),
    (-1, 0, 0),
)


def horizontal_facing_vector(facing: int) -> BlockPosition:
    """Return the saved-yaw direction for ``facing`` (south/east/north/west)."""

    return _FACING_VECTORS[int(facing) & 3]


def offset_position(
    position: BlockPosition,
    offset: BlockPosition,
) -> BlockPosition:
    return tuple(int(position[index]) + int(offset[index]) for index in range(3))  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class DoorPair:
    """The two occupied voxel cells belonging to one vertical door."""

    lower: BlockPosition
    upper: BlockPosition

    @classmethod
    def from_lower(cls, lower: BlockPosition) -> "DoorPair":
        x, y, z = map(int, lower)
        return cls((x, y, z), (x, y + 1, z))

    @property
    def cells(self) -> tuple[BlockPosition, BlockPosition]:
        return self.lower, self.upper


def find_door_pair(
    clicked: BlockPosition,
    get_block: BlockGetter,
    door_block_ids: Iterable[int],
) -> DoorPair | None:
    """Resolve either half of a legacy or stateful two-block door.

    Ambiguous three-high runs are rejected instead of silently pairing the
    middle block with one neighbor.  That makes corrupt/orphaned world data safe
    for callers that will mutate both returned cells atomically.
    """

    door_ids = frozenset(int(block_id) for block_id in door_block_ids)
    x, y, z = map(int, clicked)
    if int(get_block(x, y, z)) not in door_ids:
        return None
    below_is_door = int(get_block(x, y - 1, z)) in door_ids
    above_is_door = int(get_block(x, y + 1, z)) in door_ids
    if below_is_door == above_is_door:
        return None
    lower = (x, y - 1, z) if below_is_door else (x, y, z)
    return DoorPair.from_lower(lower)


@dataclass(frozen=True, slots=True)
class DoorAnimationState:
    """Authoritative target state plus interpolated hinged-panel openness."""

    pair: DoorPair
    facing: int
    hinge: DoorHinge = "left"
    open: bool = False
    openness: float = 0.0
    duration: float = DEFAULT_DOOR_ANIMATION_SECONDS

    def __post_init__(self) -> None:
        if self.hinge not in ("left", "right"):
            raise ValueError("Door hinge must be 'left' or 'right'")
        if not math.isfinite(float(self.openness)):
            raise ValueError("Door openness must be finite")
        if not math.isfinite(float(self.duration)) or float(self.duration) <= 0.0:
            raise ValueError("Door animation duration must be positive and finite")
        object.__setattr__(self, "facing", int(self.facing) & 3)
        object.__setattr__(self, "openness", max(0.0, min(1.0, float(self.openness))))
        object.__setattr__(self, "duration", float(self.duration))

    @classmethod
    def settled(
        cls,
        lower: BlockPosition,
        facing: int,
        *,
        hinge: DoorHinge = "left",
        open: bool = False,
        duration: float = DEFAULT_DOOR_ANIMATION_SECONDS,
    ) -> "DoorAnimationState":
        return cls(
            DoorPair.from_lower(lower),
            facing,
            hinge=hinge,
            open=bool(open),
            openness=1.0 if open else 0.0,
            duration=duration,
        )

    @property
    def target_openness(self) -> float:
        return 1.0 if self.open else 0.0

    @property
    def animating(self) -> bool:
        return not math.isclose(
            self.openness,
            self.target_openness,
            abs_tol=1.0e-9,
        )

    @property
    def swing_degrees(self) -> float:
        """Signed rotation around the hinge, suitable for a visual parent."""

        direction = -1.0 if self.hinge == "left" else 1.0
        return direction * 90.0 * self.openness

    @property
    def panel_yaw_degrees(self) -> float:
        return float(self.facing * 90) + self.swing_degrees


def toggle_door(
    state: DoorAnimationState,
    sound_hook: DoorSoundHook | None = None,
) -> DoorAnimationState:
    """Reverse a door target and emit exactly one matching sound event."""

    target_open = not state.open
    toggled = replace(state, open=target_open)
    if sound_hook is not None:
        sound_hook(DOOR_OPEN_SOUND if target_open else DOOR_CLOSE_SOUND, state.pair.lower)
    return toggled


def advance_door_animation(
    state: DoorAnimationState,
    delta_seconds: float,
) -> DoorAnimationState:
    """Move openness linearly toward its target without frame-rate overshoot."""

    raw_delta = float(delta_seconds)
    if not math.isfinite(raw_delta):
        raise ValueError("Door animation delta must be finite")
    dt = max(0.0, raw_delta)
    maximum_step = dt / state.duration
    target = state.target_openness
    if state.openness < target:
        openness = min(target, state.openness + maximum_step)
    else:
        openness = max(target, state.openness - maximum_step)
    return replace(state, openness=openness)


class BedPart(str, Enum):
    FOOT = "foot"
    HEAD = "head"


@dataclass(frozen=True, slots=True)
class BedCellState:
    position: BlockPosition
    part: BedPart
    facing: int


@dataclass(frozen=True, slots=True)
class BedPlacement:
    """A bed's atomic foot/head placement plan."""

    foot: BlockPosition
    head: BlockPosition
    facing: int

    @classmethod
    def from_foot(cls, foot: BlockPosition, facing: int) -> "BedPlacement":
        normalized_facing = int(facing) & 3
        normalized_foot = tuple(map(int, foot))
        head = offset_position(
            normalized_foot,  # type: ignore[arg-type]
            horizontal_facing_vector(normalized_facing),
        )
        return cls(normalized_foot, head, normalized_facing)  # type: ignore[arg-type]

    @property
    def cells(self) -> tuple[BedCellState, BedCellState]:
        return (
            BedCellState(self.foot, BedPart.FOOT, self.facing),
            BedCellState(self.head, BedPart.HEAD, self.facing),
        )


class BedPlacementFailure(str, Enum):
    FOOT_OCCUPIED = "foot_occupied"
    HEAD_OCCUPIED = "head_occupied"
    FOOT_UNSUPPORTED = "foot_unsupported"
    HEAD_UNSUPPORTED = "head_unsupported"


@dataclass(frozen=True, slots=True)
class BedPlacementValidation:
    placement: BedPlacement
    failure: BedPlacementFailure | None = None

    @property
    def valid(self) -> bool:
        return self.failure is None


def validate_bed_placement(
    foot: BlockPosition,
    facing: int,
    *,
    is_replaceable: PositionPredicate,
    has_solid_support: PositionPredicate,
) -> BedPlacementValidation:
    """Validate both bed cells and both supports without mutating the world."""

    placement = BedPlacement.from_foot(foot, facing)
    if not is_replaceable(placement.foot):
        return BedPlacementValidation(placement, BedPlacementFailure.FOOT_OCCUPIED)
    if not is_replaceable(placement.head):
        return BedPlacementValidation(placement, BedPlacementFailure.HEAD_OCCUPIED)
    foot_support = offset_position(placement.foot, (0, -1, 0))
    if not has_solid_support(foot_support):
        return BedPlacementValidation(placement, BedPlacementFailure.FOOT_UNSUPPORTED)
    head_support = offset_position(placement.head, (0, -1, 0))
    if not has_solid_support(head_support):
        return BedPlacementValidation(placement, BedPlacementFailure.HEAD_UNSUPPORTED)
    return BedPlacementValidation(placement)


class BedInteractionAction(str, Enum):
    SLEEP = "sleep"
    SET_RESPAWN = "set_respawn"
    PLACE_BLOCK = "place_block"
    EXPLODE = "explode"


@dataclass(frozen=True, slots=True)
class BedInteractionResult:
    action: BedInteractionAction
    set_respawn: bool
    skip_to_morning: bool
    morning_day_fraction: float | None

    @property
    def allows_block_placement(self) -> bool:
        return self.action is BedInteractionAction.PLACE_BLOCK


def resolve_bed_interaction(
    *,
    is_night: bool,
    shift_held: bool,
    dimension: str = "overworld",
) -> BedInteractionResult:
    """Resolve the bed/placement conflict before generic right-click handling.

    Overworld use records a respawn anchor and skips to morning at night.
    Nether and End use detonates the bed without changing the respawn anchor.
    Holding Shift bypasses bed use so a block may be placed against it.
    """

    if shift_held:
        return BedInteractionResult(
            BedInteractionAction.PLACE_BLOCK,
            set_respawn=False,
            skip_to_morning=False,
            morning_day_fraction=None,
        )
    if str(dimension) in ("nether", "end"):
        return BedInteractionResult(
            BedInteractionAction.EXPLODE,
            set_respawn=False,
            skip_to_morning=False,
            morning_day_fraction=None,
        )
    if is_night:
        return BedInteractionResult(
            BedInteractionAction.SLEEP,
            set_respawn=True,
            skip_to_morning=True,
            morning_day_fraction=MORNING_DAY_FRACTION,
        )
    return BedInteractionResult(
        BedInteractionAction.SET_RESPAWN,
        set_respawn=True,
        skip_to_morning=False,
        morning_day_fraction=None,
    )


@dataclass(frozen=True, slots=True)
class BlockLightSpec:
    kind: str
    level: int
    color: RGB

    def __post_init__(self) -> None:
        if not 1 <= int(self.level) <= 15:
            raise ValueError("Block-light level must be in 1..15")
        if len(self.color) != 3 or not all(
            math.isfinite(float(channel)) and 0.0 <= float(channel) <= 1.0
            for channel in self.color
        ):
            raise ValueError("Block-light RGB channels must be finite values in 0..1")
        object.__setattr__(self, "level", int(self.level))
        object.__setattr__(self, "color", tuple(map(float, self.color)))

    @property
    def radius(self) -> float:
        return float(self.level)


DEFAULT_BLOCK_LIGHT_SPECS: Final[Mapping[int, BlockLightSpec]] = {
    LAMP_BLOCK: BlockLightSpec("village_lantern", 15, (1.0, 0.70, 0.32)),
    VILLAGE_TORCH: BlockLightSpec("torch", 14, (1.0, 0.62, 0.24)),
    VILLAGE_WALL_TORCH: BlockLightSpec("wall_torch", 14, (1.0, 0.62, 0.24)),
    GLOWSTONE: BlockLightSpec("glowstone", 15, (1.0, 0.78, 0.48)),
    JACK_O_LANTERN: BlockLightSpec("jack_o_lantern", 15, (1.0, 0.66, 0.27)),
}


@dataclass(frozen=True, slots=True)
class BlockLightSource:
    cell: BlockPosition
    block_id: int
    spec: BlockLightSpec

    @property
    def position(self) -> WorldPosition:
        x, y, z = self.cell
        return float(x) + 0.5, float(y) + 0.5, float(z) + 0.5


def block_light_source(
    cell: BlockPosition,
    block_id: int,
    specs: Mapping[int, BlockLightSpec] = DEFAULT_BLOCK_LIGHT_SPECS,
) -> BlockLightSource | None:
    spec = specs.get(int(block_id))
    if spec is None:
        return None
    return BlockLightSource(tuple(map(int, cell)), int(block_id), spec)  # type: ignore[arg-type]


def _distance_squared(a: WorldPosition, b: WorldPosition) -> float:
    return sum((float(a[index]) - float(b[index])) ** 2 for index in range(3))


def select_block_light_sources(
    block_cells: Iterable[tuple[BlockPosition, int]],
    observer: WorldPosition,
    *,
    max_sources: int = 8,
    max_distance: float | None = None,
    specs: Mapping[int, BlockLightSpec] = DEFAULT_BLOCK_LIGHT_SPECS,
) -> tuple[BlockLightSource, ...]:
    """Select deterministic nearest emitters for a bounded shader uniform list."""

    limit = max(0, int(max_sources))
    if limit == 0:
        return ()
    if max_distance is None:
        distance_limit = math.inf
    else:
        raw_distance_limit = float(max_distance)
        if not math.isfinite(raw_distance_limit):
            raise ValueError("Block-light selection distance must be finite")
        distance_limit = max(0.0, raw_distance_limit)
    limit_squared = distance_limit * distance_limit
    candidates: list[tuple[float, BlockPosition, BlockLightSource]] = []
    seen: set[BlockPosition] = set()
    observer_position = tuple(map(float, observer))
    for cell, block_id in block_cells:
        source = block_light_source(cell, block_id, specs)
        if source is None or source.cell in seen:
            continue
        seen.add(source.cell)
        distance_squared = _distance_squared(source.position, observer_position)  # type: ignore[arg-type]
        if distance_squared <= limit_squared:
            candidates.append((distance_squared, source.cell, source))
    candidates.sort(key=lambda item: (item[0], item[1]))
    return tuple(item[2] for item in candidates[:limit])


def smooth_block_light_attenuation(distance: float, radius: float) -> float:
    """Return a smooth quadratic radial falloff in ``0..1``."""

    raw_distance = float(distance)
    extent = float(radius)
    if not math.isfinite(raw_distance) or not math.isfinite(extent) or extent <= 0.0:
        raise ValueError("Light distance/radius must be finite and radius positive")
    value = max(0.0, raw_distance)
    remaining = max(0.0, 1.0 - value / extent)
    return remaining * remaining


def minecraft_block_light_level(
    source: BlockLightSource,
    target_cell: BlockPosition,
) -> int:
    """Return unobstructed Minecraft-style taxicab propagation at one cell."""

    distance = sum(abs(int(target_cell[index]) - source.cell[index]) for index in range(3))
    return max(0, source.spec.level - distance)


def block_light_brightness(
    point: WorldPosition,
    sources: Iterable[BlockLightSource],
    *,
    ambient_brightness: float,
) -> float:
    """Blend the strongest local emitter into the current day/night ambient.

    Using the strongest contribution matches Minecraft's non-additive block
    light levels and avoids making clusters of torches overexpose the scene.
    The available headroom grows as ambient light falls, making the same source
    clearly visible at night and in darker areas without disappearing by day.
    """

    ambient = max(0.0, min(1.0, float(ambient_brightness)))
    if not math.isfinite(float(ambient_brightness)):
        raise ValueError("Ambient brightness must be finite")
    target = tuple(map(float, point))
    strongest = 0.0
    for source in sources:
        distance = math.sqrt(_distance_squared(source.position, target))  # type: ignore[arg-type]
        contribution = (
            source.spec.level
            / 15.0
            * smooth_block_light_attenuation(distance, source.spec.radius)
        )
        strongest = max(strongest, contribution)
    return ambient + (1.0 - ambient) * strongest


__all__ = (
    "BedCellState",
    "BedInteractionAction",
    "BedInteractionResult",
    "BedPart",
    "BedPlacement",
    "BedPlacementFailure",
    "BedPlacementValidation",
    "BlockLightSource",
    "BlockLightSpec",
    "DEFAULT_BLOCK_LIGHT_SPECS",
    "DEFAULT_DOOR_ANIMATION_SECONDS",
    "DOOR_CLOSE_SOUND",
    "DOOR_OPEN_SOUND",
    "DoorAnimationState",
    "DoorPair",
    "MORNING_DAY_FRACTION",
    "advance_door_animation",
    "block_light_brightness",
    "block_light_source",
    "find_door_pair",
    "horizontal_facing_vector",
    "minecraft_block_light_level",
    "offset_position",
    "resolve_bed_interaction",
    "select_block_light_sources",
    "smooth_block_light_attenuation",
    "toggle_door",
    "validate_bed_placement",
)
