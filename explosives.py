"""Dimension-aware TNT fuse and explosion orchestration.

The compact engine keeps block storage, rendering, mobs, player survival, item
drops and audio in separate modules.  This module deliberately imports none of
those systems.  Instead it exposes small event records and callback hooks that
the runtime can adapt to its concrete objects.

Placed TNT is removed through ``world.set_block`` before it becomes a
``PrimedTNT``.  It falls under gravity, collides with terrain, and pauses with
its fuse outside the active loaded area.  When the fuse expires the controller
delegates terrain damage
to the world's existing ``explode_blocks(center, radius)`` method, snapshots
the affected cells around that call so block-drop callbacks receive the old
block IDs, and primes TNT found inside the blast before the terrain helper can
delete it.  This preserves the established world implementation while adding
chain reactions without a hard dependency on its block registry.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Callable, Iterable, Protocol, Sequence


Vec3 = tuple[float, float, float]
Voxel = tuple[int, int, int]
_TNT_HALF_EXTENT = 0.49
_COLLISION_EPSILON = 1e-9


class ExplosionWorld(Protocol):
    """Minimum world surface consumed by :class:`ExplosionController`."""

    dimension: str

    def get_block(self, x: int, y: int, z: int) -> int: ...

    def is_solid(self, x: float | int, y: float | int, z: float | int) -> bool: ...

    def set_block(
        self,
        x: int,
        y: int,
        z: int,
        block_id: int,
        rotation: int = 0,
    ) -> bool: ...

    def explode_blocks(self, center: Vec3, radius: float) -> object: ...


@dataclass(frozen=True, slots=True)
class RadialDamageTarget:
    """A runtime-owned target paired with the point used for blast distance."""

    target: object
    position: Vec3


@dataclass(frozen=True, slots=True)
class ExplosionDamageEvent:
    """Typed raw-damage request for the shared player or mob resolver."""

    target: object
    amount: int
    source: str
    category: str
    owner: object | None
    dimension: str
    center: Vec3
    target_position: Vec3
    distance: float
    radius: float
    exposure: float
    knockback: Vec3


@dataclass(frozen=True, slots=True)
class ExplodedBlockEvent:
    """One block that the world helper actually changed to air."""

    voxel: Voxel
    block_id: int
    dimension: str
    center: Vec3
    source: str
    owner: object | None


@dataclass(frozen=True, slots=True)
class ExplodableBlockStructure:
    """A multi-cell object which a blast must destroy as one unit.

    ``cells`` contains every occupied voxel.  The separate drop fields let the
    integration fold internal upper/head block IDs back to one collectible
    item without teaching this renderer-neutral controller about doors or beds.
    """

    cells: tuple[Voxel, ...]
    drop_voxel: Voxel
    drop_block_id: int


@dataclass(frozen=True, slots=True)
class ExplosionFlashEvent:
    position: Vec3
    dimension: str
    radius: float
    duration: float
    source: str


@dataclass(frozen=True, slots=True)
class ExplosionSoundEvent:
    key: str
    position: Vec3
    dimension: str
    source: str


@dataclass(frozen=True, slots=True)
class FuseAnimationState:
    """Renderer-neutral state for the familiar accelerating TNT flash."""

    visible: bool
    elapsed: float
    remaining: float
    progress: float
    flash_period: float
    flash_on: bool
    pulse_scale: float


@dataclass(slots=True)
class PrimedTNT:
    """Moving primed-TNT body; a visual adapter may attach any handle."""

    entity_id: int
    position: Vec3
    dimension: str
    fuse_total: float
    fuse_remaining: float
    source: str
    owner: object | None = None
    origin_voxel: Voxel | None = None
    chain_depth: int = 0
    age: float = 0.0
    visual_handle: object | None = None
    vertical_velocity: float = 0.0
    grounded: bool = False


@dataclass(frozen=True, slots=True)
class ExplosionResult:
    """Observable result of one completed blast."""

    origin_id: int | None
    dimension: str
    center: Vec3
    radius: float
    world_reported_changes: int
    destroyed_blocks: tuple[ExplodedBlockEvent, ...]
    chain_primed_ids: tuple[int, ...]
    player_damage: ExplosionDamageEvent | None
    mob_damage: tuple[ExplosionDamageEvent, ...]


PlayerTargetProvider = Callable[[str], RadialDamageTarget | None]
MobTargetProvider = Callable[[str], Iterable[RadialDamageTarget]]
DamageCallback = Callable[[ExplosionDamageEvent], object]
LifecycleTokenProvider = Callable[[], object]
ExposureCallback = Callable[[RadialDamageTarget, Vec3, str], float]
BlockDropCallback = Callable[[ExplodedBlockEvent], object]
BlockStructureCallback = Callable[
    [Voxel, int], ExplodableBlockStructure | None
]
FlashCallback = Callable[[ExplosionFlashEvent], object]
SoundCallback = Callable[[ExplosionSoundEvent], object]
PrimedSpawnCallback = Callable[[PrimedTNT], object | None]
PrimedUpdateCallback = Callable[[PrimedTNT, FuseAnimationState], object]
PrimedDestroyCallback = Callable[[PrimedTNT], object]
BlockDestructionPredicate = Callable[[int, Voxel], bool]


def _vec3(value: Sequence[float]) -> Vec3:
    if len(value) != 3:
        raise ValueError("A position must contain exactly three coordinates")
    return float(value[0]), float(value[1]), float(value[2])


def _voxel(value: Sequence[int | float]) -> Voxel:
    if len(value) != 3:
        raise ValueError("A voxel must contain exactly three coordinates")
    return math.floor(value[0]), math.floor(value[1]), math.floor(value[2])


def _distance(first: Vec3, second: Vec3) -> float:
    return math.sqrt(
        (second[0] - first[0]) ** 2
        + (second[1] - first[1]) ** 2
        + (second[2] - first[2]) ** 2
    )


class ExplosionController:
    """Own primed TNT and fan completed blasts into existing game systems.

    The target providers return lightweight :class:`RadialDamageTarget`
    records.  Damage callbacks then receive raw typed damage events; player
    armour, invulnerability, mob hurt animation and death handling remain the
    responsibility of their respective shared resolvers.

    Inactive dimensions are treated like unloaded Minecraft dimensions: their
    fuses pause and their visuals receive ``visible=False`` until that dimension
    becomes active again.
    """

    def __init__(
        self,
        world: ExplosionWorld,
        *,
        tnt_block_id: int,
        air_block_id: int = 0,
        fuse_seconds: float = 4.0,
        blast_radius: float = 4.0,
        damage_radius: float | None = None,
        max_damage: int = 15,
        max_knockback: float = 8.0,
        chain_fuse_range: tuple[float, float] = (0.5, 1.5),
        flash_duration: float = 0.38,
        prime_sound: str = "entity.tnt.primed",
        explosion_sound: str = "entity.generic.explode",
        damage_category: str = "explosion",
        dimension_provider: Callable[[], str] | None = None,
        player_target: PlayerTargetProvider | None = None,
        mob_targets: MobTargetProvider | None = None,
        damage_player: DamageCallback | None = None,
        damage_mob: DamageCallback | None = None,
        exposure: ExposureCallback | None = None,
        block_drop: BlockDropCallback | None = None,
        block_structure: BlockStructureCallback | None = None,
        flash: FlashCallback | None = None,
        sound: SoundCallback | None = None,
        primed_spawn: PrimedSpawnCallback | None = None,
        primed_update: PrimedUpdateCallback | None = None,
        primed_destroy: PrimedDestroyCallback | None = None,
        can_destroy_block: BlockDestructionPredicate | None = None,
        lifecycle_token: LifecycleTokenProvider | None = None,
        cell_loaded: Callable[[int, int], bool] | None = None,
        gravity: float = 24.0,
        terminal_fall_speed: float = 30.0,
        rng_seed: int = 0,
    ) -> None:
        if int(tnt_block_id) == int(air_block_id):
            raise ValueError("TNT and air block IDs must be different")
        if float(fuse_seconds) <= 0.0:
            raise ValueError("TNT fuse must be positive")
        if float(blast_radius) <= 0.0:
            raise ValueError("Explosion radius must be positive")
        if damage_radius is not None and float(damage_radius) <= 0.0:
            raise ValueError("Damage radius must be positive")
        if int(max_damage) < 0:
            raise ValueError("Maximum explosion damage cannot be negative")
        chain_min, chain_max = map(float, chain_fuse_range)
        if chain_min <= 0.0 or chain_max < chain_min:
            raise ValueError("Invalid chain-fuse range")
        if not math.isfinite(float(gravity)) or float(gravity) < 0.0:
            raise ValueError("TNT gravity must be finite and non-negative")
        if (
            not math.isfinite(float(terminal_fall_speed))
            or float(terminal_fall_speed) <= 0.0
        ):
            raise ValueError("TNT terminal fall speed must be finite and positive")

        self.world = world
        self.tnt_block_id = int(tnt_block_id)
        self.air_block_id = int(air_block_id)
        self.fuse_seconds = float(fuse_seconds)
        self.blast_radius = float(blast_radius)
        self.damage_radius = (
            float(damage_radius)
            if damage_radius is not None
            else self.blast_radius * 2.0
        )
        self.max_damage = int(max_damage)
        self.max_knockback = max(0.0, float(max_knockback))
        self.chain_fuse_range = (chain_min, chain_max)
        self.flash_duration = max(0.0, float(flash_duration))
        self.prime_sound = str(prime_sound)
        self.explosion_sound = str(explosion_sound)
        self.damage_category = str(damage_category)
        self._dimension_provider = dimension_provider or (
            lambda: str(self.world.dimension)
        )
        self._player_target = player_target
        self._mob_targets = mob_targets
        self._damage_player = damage_player
        self._damage_mob = damage_mob
        self._exposure = exposure
        self._block_drop = block_drop
        self._block_structure = block_structure
        self._flash = flash
        self._sound = sound
        self._primed_spawn = primed_spawn
        self._primed_update = primed_update
        self._primed_destroy = primed_destroy
        self._can_destroy_block = can_destroy_block
        self._lifecycle_token_provider = lifecycle_token
        self._cell_loaded = cell_loaded
        self.gravity = float(gravity)
        self.terminal_fall_speed = float(terminal_fall_speed)
        self._rng = random.Random(int(rng_seed))
        self._next_entity_id = 1
        self._primed: dict[int, PrimedTNT] = {}
        self._primed_origins: dict[tuple[str, Voxel], int] = {}

    @property
    def active_dimension(self) -> str:
        return str(self._dimension_provider())

    @property
    def primed(self) -> tuple[PrimedTNT, ...]:
        """Return primed entities in deterministic creation order."""

        return tuple(self._primed[key] for key in sorted(self._primed))

    def primed_in_dimension(self, dimension: str) -> tuple[PrimedTNT, ...]:
        name = str(dimension)
        return tuple(item for item in self.primed if item.dimension == name)

    def _current_lifecycle_token(self) -> tuple[str, object | None]:
        """Identify the active player/world life observed by one update pass."""

        token = (
            self._lifecycle_token_provider()
            if self._lifecycle_token_provider is not None
            else None
        )
        return self.active_dimension, token

    def animation_state(
        self,
        primed: PrimedTNT,
        *,
        visible: bool | None = None,
    ) -> FuseAnimationState:
        """Calculate an accelerating flash without depending on frame rate."""

        total = max(1e-9, float(primed.fuse_total))
        remaining = max(0.0, float(primed.fuse_remaining))
        progress = max(0.0, min(1.0, 1.0 - remaining / total))
        # Minecraft's primed renderer flashes increasingly often near zero.
        # The fourth-power pulse keeps the early fuse calm and makes the final
        # seconds unmistakable without permanently enlarging the entity.
        flash_period = 0.24 + (0.045 - 0.24) * progress
        flash_on = bool(
            primed.age > 0.0
            and int(primed.age / max(0.001, flash_period)) & 1
        )
        pulse_scale = 1.0 + (progress ** 4) * (0.10 if flash_on else 0.035)
        return FuseAnimationState(
            visible=(
                primed.dimension == self.active_dimension
                and self._primed_area_loaded(primed)
            )
            if visible is None
            else bool(visible),
            elapsed=max(0.0, float(primed.age)),
            remaining=remaining,
            progress=progress,
            flash_period=flash_period,
            flash_on=flash_on,
            pulse_scale=pulse_scale,
        )

    def ignite(
        self,
        voxel: Sequence[int | float],
        *,
        dimension: str | None = None,
        source: str = "TNT-Explosion",
        owner: object | None = None,
        fuse_seconds: float | None = None,
    ) -> PrimedTNT | None:
        """Replace one active-dimension TNT block with a primed entity."""

        target_dimension = self.active_dimension if dimension is None else str(dimension)
        if target_dimension != self.active_dimension:
            return None
        cell = _voxel(voxel)
        if int(self.world.get_block(*cell)) != self.tnt_block_id:
            return None
        if not self._set_block(*cell, self.air_block_id):
            return None
        return self._create_primed(
            (cell[0] + 0.5, cell[1] + 0.5, cell[2] + 0.5),
            target_dimension,
            source=str(source),
            owner=owner,
            fuse_seconds=self.fuse_seconds if fuse_seconds is None else fuse_seconds,
            origin_voxel=cell,
            chain_depth=0,
        )

    def prime_position(
        self,
        position: Sequence[float],
        *,
        dimension: str | None = None,
        source: str = "TNT-Explosion",
        owner: object | None = None,
        fuse_seconds: float | None = None,
        origin_voxel: Sequence[int | float] | None = None,
        chain_depth: int = 0,
    ) -> PrimedTNT:
        """Create logical primed TNT after an external system removed its block."""

        target_dimension = self.active_dimension if dimension is None else str(dimension)
        origin = None if origin_voxel is None else _voxel(origin_voxel)
        return self._create_primed(
            _vec3(position),
            target_dimension,
            source=str(source),
            owner=owner,
            fuse_seconds=self.fuse_seconds if fuse_seconds is None else fuse_seconds,
            origin_voxel=origin,
            chain_depth=max(0, int(chain_depth)),
        )

    def _create_primed(
        self,
        position: Vec3,
        dimension: str,
        *,
        source: str,
        owner: object | None,
        fuse_seconds: float,
        origin_voxel: Voxel | None,
        chain_depth: int,
    ) -> PrimedTNT:
        fuse = float(fuse_seconds)
        if fuse <= 0.0:
            raise ValueError("TNT fuse must be positive")
        origin_key = (str(dimension), origin_voxel) if origin_voxel is not None else None
        if origin_key is not None and origin_key in self._primed_origins:
            return self._primed[self._primed_origins[origin_key]]

        entity_id = self._next_entity_id
        self._next_entity_id += 1
        primed = PrimedTNT(
            entity_id=entity_id,
            position=position,
            dimension=str(dimension),
            fuse_total=fuse,
            fuse_remaining=fuse,
            source=str(source),
            owner=owner,
            origin_voxel=origin_voxel,
            chain_depth=max(0, int(chain_depth)),
        )
        self._primed[entity_id] = primed
        if origin_key is not None:
            self._primed_origins[origin_key] = entity_id
        if self._primed_spawn is not None:
            primed.visual_handle = self._primed_spawn(primed)
        self._emit_sound(self.prime_sound, primed.position, primed.dimension, primed.source)
        if self._primed_update is not None:
            self._primed_update(primed, self.animation_state(primed))
        return primed

    def update(self, dt: float) -> tuple[ExplosionResult, ...]:
        """Advance loaded, active TNT motion/fuses and return this tick's blasts."""

        elapsed = max(0.0, float(dt))
        if not math.isfinite(elapsed):
            raise ValueError("TNT update duration must be finite")
        active_dimension = self.active_dimension
        active_lifecycle = self._current_lifecycle_token()
        detonations: list[ExplosionResult] = []
        # A tuple means TNT primed by this tick's chain reaction starts on the
        # next update rather than losing part of its shortened fuse immediately.
        for primed in tuple(self.primed):
            if self._current_lifecycle_token() != active_lifecycle:
                break
            active = (
                primed.dimension == active_dimension
                and self._primed_area_loaded(primed)
            )
            if active and elapsed > 0.0:
                # A slow frame must explode where TNT was when its fuse ended,
                # not where the remainder of that frame would have taken it.
                self._move_primed(primed, min(elapsed, primed.fuse_remaining))
                primed.age += elapsed
                primed.fuse_remaining = max(0.0, primed.fuse_remaining - elapsed)
            if self._primed_update is not None:
                self._primed_update(
                    primed,
                    self.animation_state(primed, visible=active),
                )
            if self._current_lifecycle_token() != active_lifecycle:
                break
            if active and primed.fuse_remaining <= 0.0:
                result = self.detonate(primed.entity_id)
                if result is not None:
                    detonations.append(result)
                if self._current_lifecycle_token() != active_lifecycle:
                    break
        return tuple(detonations)

    def _primed_footprint(self, primed: PrimedTNT) -> tuple[tuple[int, int], ...]:
        """Every horizontal voxel overlapped by the 0.98-block TNT body."""

        x, _y, z = primed.position
        return tuple(
            (voxel_x, voxel_z)
            for voxel_x in range(
                math.floor(x - _TNT_HALF_EXTENT + _COLLISION_EPSILON),
                math.floor(x + _TNT_HALF_EXTENT - _COLLISION_EPSILON) + 1,
            )
            for voxel_z in range(
                math.floor(z - _TNT_HALF_EXTENT + _COLLISION_EPSILON),
                math.floor(z + _TNT_HALF_EXTENT - _COLLISION_EPSILON) + 1,
            )
        )

    def _primed_area_loaded(self, primed: PrimedTNT) -> bool:
        # Unloaded terrain often reads as AIR.  Pause both motion and fuse until
        # every overlapped column is available rather than falling through it.
        return self._cell_loaded is None or all(
            self._cell_loaded(x, z) for x, z in self._primed_footprint(primed)
        )

    def _move_primed(self, primed: PrimedTNT, elapsed: float) -> None:
        """Integrate gravity and sweep the bottom face through crossed voxels.

        The analytical displacement makes free fall independent of frame rate.
        Checking every crossed voxel layer prevents a fast TNT entity from
        tunnelling through a one-block floor during a long frame.
        """

        if elapsed <= 0.0:
            return
        speed_limit = self.terminal_fall_speed
        velocity = max(-speed_limit, min(0.0, primed.vertical_velocity))
        acceleration_time = (
            min(elapsed, max(0.0, (speed_limit + velocity) / self.gravity))
            if self.gravity > 0.0
            else 0.0
        )
        if self.gravity > 0.0:
            displacement = (
                velocity * acceleration_time
                - 0.5 * self.gravity * acceleration_time * acceleration_time
                - speed_limit * (elapsed - acceleration_time)
            )
        else:
            displacement = velocity * elapsed
        primed.vertical_velocity = max(
            -speed_limit, velocity - self.gravity * elapsed
        )
        if displacement >= 0.0:
            return

        x, y, z = primed.position
        bottom = y - _TNT_HALF_EXTENT
        target_bottom = bottom + displacement
        solid = getattr(self.world, "is_solid", None)
        footprint = self._primed_footprint(primed)
        for voxel_y in range(
            math.floor(bottom - _COLLISION_EPSILON),
            math.floor(target_bottom - _COLLISION_EPSILON) - 1,
            -1,
        ):
            for voxel_x, voxel_z in footprint:
                blocked = (
                    bool(solid(voxel_x, voxel_y, voxel_z))
                    if callable(solid)
                    else int(self.world.get_block(voxel_x, voxel_y, voxel_z))
                    != self.air_block_id
                )
                if blocked:
                    primed.position = (x, voxel_y + 1.0 + _TNT_HALF_EXTENT, z)
                    primed.vertical_velocity = 0.0
                    primed.grounded = True
                    return

        primed.position = (x, y + displacement, z)
        primed.grounded = False

    def detonate(self, entity_id: int) -> ExplosionResult | None:
        """Detonate one primed entity if its dimension is currently active."""

        primed = self._primed.get(int(entity_id))
        if (
            primed is None
            or primed.dimension != self.active_dimension
            or not self._primed_area_loaded(primed)
        ):
            return None
        self._remove_primed(primed)
        return self.explode(
            primed.position,
            dimension=primed.dimension,
            source=primed.source,
            owner=primed.owner,
            chain_depth=primed.chain_depth,
            origin_id=primed.entity_id,
        )

    def cancel(self, entity_id: int, *, restore_origin: bool = False) -> bool:
        """Cancel one fuse, optionally putting its source TNT block back.

        Restoration is deliberately conservative: it never overwrites another
        block and leaves the primed entity alive when the world rejects the
        write.  Dimension-aware worlds can restore unloaded/inactive origins;
        compact legacy adapters retain the active-dimension-only behaviour.
        """

        primed = self._primed.get(int(entity_id))
        if primed is None:
            return False
        if restore_origin:
            return self.restore_origin(primed.entity_id)
        self._remove_primed(primed)
        return True

    def restore_origin(self, entity_id: int) -> bool:
        """Restore an undetonated primed TNT block without overwriting terrain."""

        primed = self._primed.get(int(entity_id))
        if primed is None or primed.origin_voxel is None:
            return False
        cell = primed.origin_voxel

        compare_and_set = getattr(
            self.world,
            "compare_and_set_block_in_dimension",
            None,
        )
        if callable(compare_and_set):
            restored = bool(
                compare_and_set(
                    primed.dimension,
                    *cell,
                    self.air_block_id,
                    self.tnt_block_id,
                    0,
                )
            )
            if restored:
                self._remove_primed(primed)
            return restored

        if primed.dimension != self.active_dimension:
            return False
        current = int(self.world.get_block(*cell))
        if current == self.tnt_block_id:
            # Another teardown pass may already have restored the block.  The
            # logical fuse can now be removed idempotently.
            self._remove_primed(primed)
            return True
        if current != self.air_block_id:
            return False
        if not self._set_block(*cell, self.tnt_block_id):
            return False
        self._remove_primed(primed)
        return True

    def clear_dimension(self, dimension: str) -> int:
        selected = tuple(self.primed_in_dimension(str(dimension)))
        for primed in selected:
            self._remove_primed(primed)
        return len(selected)

    def _remove_primed(self, primed: PrimedTNT) -> None:
        self._primed.pop(primed.entity_id, None)
        if primed.origin_voxel is not None:
            self._primed_origins.pop((primed.dimension, primed.origin_voxel), None)
        if self._primed_destroy is not None:
            self._primed_destroy(primed)

    def explode(
        self,
        center: Sequence[float],
        *,
        dimension: str | None = None,
        source: str = "Explosion",
        owner: object | None = None,
        chain_depth: int = 0,
        origin_id: int | None = None,
        radius: float | None = None,
        damage_radius: float | None = None,
        max_damage: int | None = None,
        creates_fire: bool = False,
    ) -> ExplosionResult:
        """Execute a blast through the current world's existing block helper.

        This public entry point also lets Creepers or future explosive entities
        share TNT chain reactions, damage, block drops, flash and audio.
        """

        target_dimension = self.active_dimension if dimension is None else str(dimension)
        if target_dimension != self.active_dimension:
            raise ValueError("Cannot explode terrain in an inactive dimension")
        blast_lifecycle = self._current_lifecycle_token()
        blast_center = _vec3(center)
        blast_radius = self.blast_radius if radius is None else float(radius)
        if blast_radius <= 0.0:
            raise ValueError("Explosion radius must be positive")
        hurt_radius = self.damage_radius if damage_radius is None else float(damage_radius)
        if hurt_radius <= 0.0:
            raise ValueError("Damage radius must be positive")
        hurt_maximum = self.max_damage if max_damage is None else int(max_damage)
        if hurt_maximum < 0:
            raise ValueError("Maximum explosion damage cannot be negative")

        # Exposure must be sampled before ``explode_blocks`` removes the wall
        # that is shielding a target.  Damage callbacks are still dispatched
        # after terrain, sound and flash handling, matching the established
        # integration order.
        player_damage = self._damage_player_target(
            blast_center,
            target_dimension,
            hurt_radius,
            hurt_maximum,
            source=str(source),
            owner=owner,
            emit=False,
        )
        mob_damage = self._damage_mob_targets(
            blast_center,
            target_dimension,
            hurt_radius,
            hurt_maximum,
            source=str(source),
            owner=owner,
            emit=False,
        )

        before = self._snapshot_blocks(blast_center, blast_radius)
        structures = self._snapshot_structures(before)
        structured_cells = {
            cell
            for _structure, originals in structures
            for cell, _block_id, _rotation in originals
        }
        chain_primed: list[PrimedTNT] = []
        chain_voxels: set[Voxel] = set()
        for cell, block_id in sorted(before.items()):
            if block_id != self.tnt_block_id:
                continue
            if not self._set_block(*cell, self.air_block_id):
                continue
            chain_fuse = self._rng.uniform(*self.chain_fuse_range)
            chained = self._create_primed(
                (cell[0] + 0.5, cell[1] + 0.5, cell[2] + 0.5),
                target_dimension,
                source=str(source),
                owner=owner,
                fuse_seconds=chain_fuse,
                origin_voxel=cell,
                chain_depth=max(0, int(chain_depth)) + 1,
            )
            chain_voxels.add(cell)
            chain_primed.append(chained)

        reported_changes = self._explode_world(blast_center, blast_radius, before)
        destroyed: list[ExplodedBlockEvent] = []
        for structure, originals in structures:
            # The ragged blast edge may select only one half.  Once either
            # in-radius cell was really removed, complete the structure as one
            # transaction (or restore every original cell on failure).
            impacted = any(
                cell in before
                and int(self.world.get_block(*cell)) == self.air_block_id
                for cell, _block_id, _rotation in originals
            )
            if not impacted or not self._destroy_structure_atomically(originals):
                continue
            for cell, previous, _rotation in originals:
                destroyed.append(
                    ExplodedBlockEvent(
                        voxel=cell,
                        block_id=previous,
                        dimension=target_dimension,
                        center=blast_center,
                        source=str(source),
                        owner=owner,
                    )
                )
            if self._block_drop is not None:
                self._block_drop(
                    ExplodedBlockEvent(
                        voxel=structure.drop_voxel,
                        block_id=structure.drop_block_id,
                        dimension=target_dimension,
                        center=blast_center,
                        source=str(source),
                        owner=owner,
                    )
                )

        for cell, previous in sorted(before.items()):
            if cell in chain_voxels or cell in structured_cells:
                continue
            if int(self.world.get_block(*cell)) != self.air_block_id:
                continue
            event = ExplodedBlockEvent(
                voxel=cell,
                block_id=previous,
                dimension=target_dimension,
                center=blast_center,
                source=str(source),
                owner=owner,
            )
            destroyed.append(event)
            if self._block_drop is not None:
                self._block_drop(event)

        # Bed explosions ignite supported, exposed cells before a lethal
        # damage callback can move the player/world into a different life.
        if creates_fire and self._current_lifecycle_token() == blast_lifecycle:
            self._ignite_blast_fire(blast_center, blast_radius, blast_lifecycle)

        self._emit_sound(
            self.explosion_sound,
            blast_center,
            target_dimension,
            str(source),
        )
        if self._flash is not None and self.flash_duration > 0.0:
            self._flash(
                ExplosionFlashEvent(
                    position=blast_center,
                    dimension=target_dimension,
                    radius=blast_radius,
                    duration=self.flash_duration,
                    source=str(source),
                )
            )

        # Deliver every target captured in this dimension before a lethal player
        # callback can synchronously respawn into another one.  Otherwise the mob
        # adapter correctly rejects the now-inactive dimension and survivors miss
        # damage from the same already-completed blast.
        if self._damage_mob is not None:
            for event in mob_damage:
                self._damage_mob(event)
        if player_damage is not None and self._damage_player is not None:
            self._damage_player(player_damage)
        return ExplosionResult(
            origin_id=origin_id,
            dimension=target_dimension,
            center=blast_center,
            radius=blast_radius,
            world_reported_changes=reported_changes,
            destroyed_blocks=tuple(destroyed),
            chain_primed_ids=tuple(item.entity_id for item in chain_primed),
            player_damage=player_damage,
            mob_damage=mob_damage,
        )

    def _snapshot_blocks(self, center: Vec3, radius: float) -> dict[Voxel, int]:
        result: dict[Voxel, int] = {}
        radius_squared = radius * radius
        for x in range(math.floor(center[0] - radius), math.floor(center[0] + radius) + 1):
            for y in range(math.floor(center[1] - radius), math.floor(center[1] + radius) + 1):
                for z in range(math.floor(center[2] - radius), math.floor(center[2] + radius) + 1):
                    dx = x + 0.5 - center[0]
                    dy = y + 0.5 - center[1]
                    dz = z + 0.5 - center[2]
                    if dx * dx + dy * dy + dz * dz > radius_squared:
                        continue
                    if self._cell_loaded is not None and not self._cell_loaded(x, z):
                        continue
                    block_id = int(self.world.get_block(x, y, z))
                    if block_id != self.air_block_id:
                        result[(x, y, z)] = block_id
        return result

    def _ignite_blast_fire(
        self,
        center: Vec3,
        radius: float,
        lifecycle: tuple[str, object | None],
    ) -> None:
        """Seed a bounded, deterministic set of flames in this loaded blast.

        The world's fire API validates real support, water and the active-fire
        budget. Sampling never requests chunk generation or treats unloaded
        AIR placeholders as a placeable surface.
        """

        igniter = getattr(self.world, "ignite_fire", None)
        if not callable(igniter):
            return
        placed = 0
        radius_squared = radius * radius
        for x in range(math.floor(center[0] - radius), math.floor(center[0] + radius) + 1):
            for y in range(math.floor(center[1] - radius), math.floor(center[1] + radius) + 1):
                for z in range(math.floor(center[2] - radius), math.floor(center[2] + radius) + 1):
                    if self._current_lifecycle_token() != lifecycle or placed >= 24:
                        return
                    if self._cell_loaded is not None and not self._cell_loaded(x, z):
                        continue
                    if (x * 31 + y * 17 + z * 13) % 3 != 0:
                        continue
                    distance_squared = sum(
                        (component + 0.5 - origin) ** 2
                        for component, origin in zip((x, y, z), center)
                    )
                    if distance_squared > radius_squared:
                        continue
                    if int(self.world.get_block(x, y, z)) != self.air_block_id:
                        continue
                    if not self._world_is_solid((x, y - 1, z)):
                        continue
                    if igniter((x, y, z)):
                        placed += 1

    def _snapshot_structures(
        self,
        before: dict[Voxel, int],
    ) -> tuple[
        tuple[
            ExplodableBlockStructure,
            tuple[tuple[Voxel, int, int], ...],
        ],
        ...,
    ]:
        """Resolve and snapshot each blast-touched multi-cell object once."""

        if self._block_structure is None:
            return ()
        resolved: dict[
            tuple[Voxel, ...],
            tuple[
                ExplodableBlockStructure,
                tuple[tuple[Voxel, int, int], ...],
            ],
        ] = {}
        claimed: dict[Voxel, tuple[Voxel, ...]] = {}
        rotation_getter = getattr(self.world, "get_rotation", None)
        for trigger, block_id in sorted(before.items()):
            candidate = self._block_structure(trigger, block_id)
            if candidate is None:
                continue
            if not isinstance(candidate, ExplodableBlockStructure):
                raise TypeError(
                    "block_structure must return ExplodableBlockStructure or None"
                )
            cells = tuple(sorted({_voxel(cell) for cell in candidate.cells}))
            drop_voxel = _voxel(candidate.drop_voxel)
            drop_block_id = int(candidate.drop_block_id)
            if (
                len(cells) < 2
                or trigger not in cells
                or drop_voxel not in cells
                or drop_block_id == self.air_block_id
            ):
                raise ValueError("Invalid explodable multi-block structure")
            normalized = ExplodableBlockStructure(
                cells=cells,
                drop_voxel=drop_voxel,
                drop_block_id=drop_block_id,
            )
            existing = resolved.get(cells)
            if existing is not None:
                if existing[0] != normalized:
                    raise ValueError("Inconsistent structure result for shared cells")
                continue
            if any(cell in claimed for cell in cells):
                raise ValueError("Overlapping explodable structures are not supported")

            originals: list[tuple[Voxel, int, int]] = []
            for cell in cells:
                original_id = int(self.world.get_block(*cell))
                if original_id == self.air_block_id:
                    raise ValueError("Explodable structure contains an empty cell")
                rotation = (
                    int(rotation_getter(*cell)) & 3
                    if callable(rotation_getter)
                    else 0
                )
                originals.append((cell, original_id, rotation))
            resolved[cells] = normalized, tuple(originals)
            for cell in cells:
                claimed[cell] = cells
        return tuple(resolved[key] for key in sorted(resolved))

    def _destroy_structure_atomically(
        self,
        originals: tuple[tuple[Voxel, int, int], ...],
    ) -> bool:
        """Finish one partial blast or roll every cell back to its snapshot."""

        if all(
            int(self.world.get_block(*cell)) == self.air_block_id
            for cell, _block_id, _rotation in originals
        ):
            return True
        removals = tuple(
            (*cell, self.air_block_id, 0)
            for cell, _block_id, _rotation in originals
        )
        restoration = tuple(
            (*cell, block_id, rotation)
            for cell, block_id, rotation in originals
        )
        try:
            self._write_block_edits(removals)
        except Exception:
            self._write_block_edits(restoration)
            if not self._block_edits_match(restoration):
                raise RuntimeError("Could not roll back partial structure explosion")
            raise
        if self._block_edits_match(removals):
            return True
        self._write_block_edits(restoration)
        if not self._block_edits_match(restoration):
            raise RuntimeError("Could not roll back partial structure explosion")
        return False

    def _write_block_edits(
        self,
        edits: tuple[tuple[int, int, int, int, int], ...],
    ) -> None:
        setter = getattr(self.world, "set_blocks", None)
        if callable(setter):
            setter(edits)
            return
        for x, y, z, block_id, rotation in edits:
            self._set_block_state(x, y, z, block_id, rotation)

    def _block_edits_match(
        self,
        edits: tuple[tuple[int, int, int, int, int], ...],
    ) -> bool:
        return all(
            int(self.world.get_block(x, y, z)) == int(block_id)
            for x, y, z, block_id, _rotation in edits
        )

    def _explode_world(
        self,
        center: Vec3,
        radius: float,
        before: dict[Voxel, int],
    ) -> int:
        explode_blocks = getattr(self.world, "explode_blocks", None)
        if callable(explode_blocks):
            report = explode_blocks(center, radius)
            if isinstance(report, int):
                return max(0, int(report))
            try:
                return max(0, len(report))  # type: ignore[arg-type]
            except TypeError:
                return 0

        # Focused adapters may omit the bulk helper.  A predicate is mandatory
        # for this fallback so the controller never guesses whether bedrock or
        # another project-specific block is blast resistant.
        if self._can_destroy_block is None:
            raise AttributeError(
                "Explosion world has no explode_blocks method and no "
                "can_destroy_block fallback was provided"
            )
        changed = 0
        for cell, block_id in before.items():
            if block_id == self.tnt_block_id:
                continue
            if not self._can_destroy_block(block_id, cell):
                continue
            if self._set_block(*cell, self.air_block_id):
                changed += 1
        return changed

    def _damage_player_target(
        self,
        center: Vec3,
        dimension: str,
        radius: float,
        maximum: int,
        *,
        source: str,
        owner: object | None,
        emit: bool = True,
    ) -> ExplosionDamageEvent | None:
        if self._player_target is None or self._damage_player is None:
            return None
        target = self._player_target(dimension)
        if target is None:
            return None
        event = self._damage_event(target, center, dimension, radius, maximum, source, owner)
        if event is not None and emit:
            self._damage_player(event)
        return event

    def _damage_mob_targets(
        self,
        center: Vec3,
        dimension: str,
        radius: float,
        maximum: int,
        *,
        source: str,
        owner: object | None,
        emit: bool = True,
    ) -> tuple[ExplosionDamageEvent, ...]:
        if self._mob_targets is None or self._damage_mob is None:
            return ()
        events: list[ExplosionDamageEvent] = []
        for target in tuple(self._mob_targets(dimension)):
            event = self._damage_event(target, center, dimension, radius, maximum, source, owner)
            if event is None:
                continue
            if emit:
                self._damage_mob(event)
            events.append(event)
        return tuple(events)

    def _damage_event(
        self,
        target: RadialDamageTarget,
        center: Vec3,
        dimension: str,
        radius: float,
        maximum: int,
        source: str,
        owner: object | None,
    ) -> ExplosionDamageEvent | None:
        target_position = _vec3(target.position)
        distance = _distance(center, target_position)
        if distance >= radius or maximum <= 0:
            return None
        exposure = 1.0
        if self._exposure is not None:
            exposure = float(self._exposure(target, center, dimension))
        else:
            exposure = self._default_exposure(center, target_position)
        exposure = max(0.0, min(1.0, exposure))
        impact = max(0.0, 1.0 - distance / radius) * exposure
        if impact <= 0.0:
            return None
        amount = max(1, int(math.ceil(maximum * impact - 1e-9)))
        if distance <= 1e-9:
            direction = (0.0, 1.0, 0.0)
        else:
            direction = (
                (target_position[0] - center[0]) / distance,
                (target_position[1] - center[1]) / distance,
                (target_position[2] - center[2]) / distance,
            )
        knockback = tuple(
            component * self.max_knockback * impact for component in direction
        )
        return ExplosionDamageEvent(
            target=target.target,
            amount=amount,
            source=source,
            category=self.damage_category,
            owner=owner,
            dimension=dimension,
            center=center,
            target_position=target_position,
            distance=distance,
            radius=radius,
            exposure=exposure,
            knockback=knockback,  # type: ignore[arg-type]
        )

    def _default_exposure(self, center: Vec3, target_position: Vec3) -> float:
        """Return a deterministic visible fraction of a target-sized volume.

        Minecraft samples several lines across an entity bounding box rather
        than treating the target as one infinitely small point.  The shared
        target record intentionally has no renderer or collider dependency, so
        a compact 0.6 x 1.5 x 0.6 volume is sampled around its supplied damage
        point.  The real world ``is_solid`` implementation excludes fluids and
        other non-colliding blocks; small adapters can fall back to non-air
        ``get_block`` checks.
        """

        offsets_xz = (-0.3, 0.0, 0.3)
        offsets_y = (-0.75, 0.0, 0.75)
        visible = 0
        samples = 0
        for offset_x in offsets_xz:
            for offset_y in offsets_y:
                for offset_z in offsets_xz:
                    samples += 1
                    sample = (
                        target_position[0] + offset_x,
                        target_position[1] + offset_y,
                        target_position[2] + offset_z,
                    )
                    if self._ray_is_clear(center, sample):
                        visible += 1
        return visible / samples

    def _ray_is_clear(self, start: Vec3, end: Vec3) -> bool:
        """Sample a segment densely enough that it cannot skip a voxel."""

        delta = (
            end[0] - start[0],
            end[1] - start[1],
            end[2] - start[2],
        )
        longest_axis = max(abs(delta[0]), abs(delta[1]), abs(delta[2]))
        if longest_axis <= 1e-9:
            return True
        # Eight checks per crossed block make the result stable at corners and
        # faces without importing the engine's renderer-specific raycaster.
        steps = max(1, int(math.ceil(longest_axis * 8.0)))
        start_cell = _voxel(start)
        end_cell = _voxel(end)
        visited: set[Voxel] = set()
        for index in range(1, steps):
            progress = index / steps
            cell = _voxel(
                (
                    start[0] + delta[0] * progress,
                    start[1] + delta[1] * progress,
                    start[2] + delta[2] * progress,
                )
            )
            if cell == start_cell or cell == end_cell or cell in visited:
                continue
            visited.add(cell)
            if self._world_is_solid(cell):
                return False
        return True

    def _world_is_solid(self, cell: Voxel) -> bool:
        if self._cell_loaded is not None and not self._cell_loaded(cell[0], cell[2]):
            return True  # Unknown terrain shields targets; never read/generate it.
        checker = getattr(self.world, "is_solid", None)
        if callable(checker):
            return bool(checker(*cell))
        return int(self.world.get_block(*cell)) != self.air_block_id

    def _set_block(self, x: int, y: int, z: int, block_id: int) -> bool:
        return self._set_block_state(x, y, z, block_id, 0)

    def _set_block_state(
        self,
        x: int,
        y: int,
        z: int,
        block_id: int,
        rotation: int,
    ) -> bool:
        setter = getattr(self.world, "set_block")
        try:
            return bool(setter(x, y, z, block_id, rotation))
        except TypeError as with_rotation_error:
            # Small test/integration adapters sometimes expose the older
            # four-argument surface.  Retry only that documented compatibility
            # shape and preserve the original error if it also rejects the call.
            try:
                return bool(setter(x, y, z, block_id))
            except TypeError:
                raise with_rotation_error

    def _emit_sound(
        self,
        key: str,
        position: Vec3,
        dimension: str,
        source: str,
    ) -> None:
        if self._sound is None or not key:
            return
        self._sound(
            ExplosionSoundEvent(
                key=str(key),
                position=position,
                dimension=str(dimension),
                source=str(source),
            )
        )


__all__ = [
    "ExplodedBlockEvent",
    "ExplodableBlockStructure",
    "ExplosionController",
    "ExplosionDamageEvent",
    "ExplosionFlashEvent",
    "ExplosionResult",
    "ExplosionSoundEvent",
    "FuseAnimationState",
    "PrimedTNT",
    "RadialDamageTarget",
]
