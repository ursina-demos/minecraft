"""Renderer-independent boat movement, voxel collision and save validation.

Positions describe the centre of the hull's bottom.  Loaded fluid surfaces
support that bottom 0.15 blocks below their top. Wooden hulls survive only two
seconds of cumulative lava contact. Collision uses a conservative square so
turning beside a wall cannot rotate its visible corners through that wall.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from block_types import BLOCK_TYPES, LAVA, MISSING_BLOCK, WATER, is_solid_block
from player_collision import player_collision_boxes
from boat_passengers import normalize_passenger_save


Position = tuple[float, float, float]
BOAT_WIDTH = 1.35
BOAT_LENGTH = 1.7
BOAT_COLLISION_WIDTH = max(BOAT_WIDTH, BOAT_LENGTH)
BOAT_HEIGHT = 0.55
BOAT_DRAFT = 0.15
BOAT_MAX_STEP = 0.1
BOAT_BREAK_HITS = 3
BOAT_WATER_SPEED = 5.5
BOAT_LAND_SPEED = 0.65
BOAT_LAVA_BURN_SECONDS = 2.0
_SUBSTEP = 0.02
_EPSILON = 1e-6
_DIMENSIONS = frozenset(("overworld", "nether", "end"))
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,96}\Z")
_MAX_BOATS = 128
_MAX_COORDINATE = 30_000_000.0


def _finite_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    return result


def _position(value: object) -> Position:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError("boat position must contain three coordinates")
    result = tuple(_finite_number(item, "boat coordinate") for item in value)
    if any(abs(item) > _MAX_COORDINATE for item in result):
        raise ValueError("boat position is outside the supported world")
    return result  # type: ignore[return-value]


@dataclass
class BoatState:
    """Persistent hull identity and pose, with transient simulation state."""

    id: str
    dimension: str
    position: Position = (0.0, 0.0, 0.0)
    yaw: float = 0.0
    velocity: Position = (0.0, 0.0, 0.0)
    in_water: bool = False
    grounded: bool = False
    hits: int = 0
    passenger: dict | None = None
    lava_contact_elapsed: float = 0.0
    in_lava: bool = False

    @property
    def lava_burned(self) -> bool:
        return self.lava_contact_elapsed >= BOAT_LAVA_BURN_SECONDS

    def to_save(self) -> dict:
        """Return only durable data; velocity and contact flags reset on load."""
        record = {
            "id": self.id,
            "dimension": self.dimension,
            "position": [float(value) for value in self.position],
            "yaw": float(self.yaw) % 360.0,
            "hits": self.hits,
            "lava_contact_elapsed": float(self.lava_contact_elapsed),
        }
        if self.passenger is not None:
            record['passenger'] = normalize_passenger_save(self.passenger)
        return record


def normalize_boat_save(data: object) -> dict | None:
    """Validate the optional version-one save extension without losing boats.

    Missing and valid empty extensions normalize to ``None``.  Malformed or
    unsupported nonempty data raises ``ValueError`` instead of silently
    deleting an inventory-bearing entity from an existing save.
    """
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ValueError("boats extension must be an object")
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("unsupported boats save version")
    records = data.get("boats")
    if not isinstance(records, list) or len(records) > _MAX_BOATS:
        raise ValueError("boats must be a list containing at most 128 boats")
    normalized = []
    seen = set()
    passenger_slots = set()
    passenger_identities = set()
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("each boat must be an object")
        identity = record.get("id")
        if not isinstance(identity, str) or not _ID.fullmatch(identity):
            raise ValueError("boat id must be a bounded safe identifier")
        if identity in seen:
            raise ValueError("duplicate boat id")
        dimension = record.get("dimension")
        if not isinstance(dimension, str) or dimension not in _DIMENSIONS:
            raise ValueError("invalid boat dimension")
        position = _position(record.get("position"))
        yaw = _finite_number(record.get("yaw", 0.0), "boat yaw") % 360.0
        hits = record.get("hits", 0)
        if type(hits) is not int or not 0 <= hits <= BOAT_BREAK_HITS:
            raise ValueError("boat hits must be an integer between zero and three")
        lava_elapsed = _finite_number(record.get('lava_contact_elapsed', 0.0),
                                      'boat lava contact')
        if not 0.0 <= lava_elapsed <= BOAT_LAVA_BURN_SECONDS:
            raise ValueError('boat lava contact must be between zero and two seconds')
        passenger = normalize_passenger_save(record.get('passenger'))
        if passenger is not None:
            slot = passenger['spawn_slot']
            if (passenger['identity'] in passenger_identities
                    or not passenger['dynamic_spawn'] and slot in passenger_slots):
                raise ValueError('a mob cannot occupy two boats')
            passenger_identities.add(passenger['identity'])
            if not passenger['dynamic_spawn']:
                passenger_slots.add(slot)
        normalized.append(BoatState(identity, dimension, position, yaw, hits=hits,
                                    passenger=passenger,
                                    lava_contact_elapsed=lava_elapsed).to_save())
        seen.add(identity)
    ridden_id = data.get("ridden_id")
    if ridden_id is not None and (not isinstance(ridden_id, str) or ridden_id not in seen):
        raise ValueError("ridden boat does not exist")
    if not normalized:
        return None
    return {"version": 1, "boats": normalized, "ridden_id": ridden_id}


def boat_bounds(position: Sequence[float]) -> tuple[float, float, float, float, float, float]:
    """Return the hull's conservative world AABB as min XYZ, max XYZ."""
    x, y, z = map(float, position)
    radius = BOAT_COLLISION_WIDTH * 0.5
    return (x - radius, y, z - radius, x + radius, y + BOAT_HEIGHT, z + radius)


class BoatPhysics:
    """Bounded boat simulation against the active dimension's loaded voxels."""

    def __init__(self, world: object):
        self.world = world

    def _loaded(self, x: int, z: int) -> bool:
        # World.get_block returns AIR for absent chunks.  Never treat this as
        # empty navigable space, including cells touched only by hull corners.
        try:
            for method_name in ("_fluid_cell_loaded", "is_ready_for_player"):
                method = getattr(self.world, method_name, None)
                if callable(method) and not method(x, z):
                    return False
        except Exception:
            return False
        return True

    def _block(self, x: int, y: int, z: int) -> int:
        if not self._loaded(x, z):
            return MISSING_BLOCK
        try:
            block = int(self.world.get_block(x, y, z))
            return block if block in BLOCK_TYPES else MISSING_BLOCK
        except Exception:
            return MISSING_BLOCK

    def collides(self, position: Sequence[float]) -> bool:
        """Test loaded terrain using the same slab/stair boxes as the player."""
        try:
            bounds = boat_bounds(_position(tuple(position)))
        except (TypeError, ValueError, OverflowError):
            return True
        min_x, min_y, min_z, max_x, max_y, max_z = bounds
        for x in range(math.floor(min_x + _EPSILON), math.floor(max_x - _EPSILON) + 1):
            for z in range(math.floor(min_z + _EPSILON), math.floor(max_z - _EPSILON) + 1):
                if not self._loaded(x, z):
                    return True
                for y in range(math.floor(min_y + _EPSILON), math.floor(max_y - _EPSILON) + 1):
                    block = self._block(x, y, z)
                    if not is_solid_block(block):
                        continue
                    rotation_method = getattr(self.world, "get_rotation", None)
                    if not callable(rotation_method):
                        rotation_method = getattr(self.world, "get_yaw", None)
                    try:
                        rotation = int(rotation_method(x, y, z)) if callable(rotation_method) else 0
                    except Exception:
                        rotation = 0
                    for box in player_collision_boxes(block, rotation):
                        if (max_x > x + box[0] + _EPSILON
                                and min_x < x + box[3] - _EPSILON
                                and max_y > y + box[1] + _EPSILON
                                and min_y < y + box[4] - _EPSILON
                                and max_z > z + box[2] + _EPSILON
                                and min_z < z + box[5] - _EPSILON):
                            return True
        return False

    def can_place(self, position: Sequence[float]) -> bool:
        """Return whether this loaded hull position is clear (water optional)."""
        return not self.collides(position)

    def has_placement_support(self, position: Sequence[float]) -> bool:
        """New hulls need nearby fluid or actual solid contact beneath them.

        Restored boats may already be falling, so this stricter rule belongs
        to placement rather than ``can_place`` or the simulation itself.
        """
        try:
            x, y, z = _position(tuple(position))
        except (TypeError, ValueError, OverflowError):
            return False
        if not self.can_place((x, y, z)):
            return False
        return (self.water_surface((x, y, z)) is not None
                or self.lava_surface((x, y, z)) is not None
                or self.collides((x, y - .025, z)))

    def placement_position(self, voxel: Sequence[int], normal: Sequence[int]) -> Position | None:
        """Resolve a player's surface hit to the real water/slab/ground top."""
        try:
            if len(voxel) != 3 or any(type(value) is not int for value in voxel):
                return None
            x, y, z = voxel
            block = self._block(x, y, z)
            if block == MISSING_BLOCK:
                return None
            if block in (WATER, LAVA):
                surface_method = getattr(self.world, 'fluid_surface_y_at', None)
                surface = (_finite_number(surface_method(x + .5, y, z + .5, block),
                                          'fluid surface')
                           if callable(surface_method) else y + 1.)
                if not y < surface <= y + 1:
                    return None
                position = (x + .5, surface - BOAT_DRAFT, z + .5)
            else:
                # Clicking a wall/ceiling must not teleport a boat to the
                # unseen upper face. Stairs/slabs use their actual top box.
                if tuple(normal) != (0, 1, 0) or not is_solid_block(block):
                    return None
                rotation_method = getattr(self.world, 'get_rotation', None)
                if not callable(rotation_method):
                    rotation_method = getattr(self.world, 'get_yaw', None)
                rotation = int(rotation_method(x, y, z)) if callable(rotation_method) else 0
                top = max(box[4] for box in player_collision_boxes(block, rotation))
                position = (x + .5, y + top, z + .5)
            return position if self.has_placement_support(position) else None
        except Exception:
            # Surface and rotation queries may fail while a chunk changes;
            # fail closed instead of consuming an item at an invented top.
            return None

    def water_surface(self, position: Sequence[float]) -> float | None:
        return self._fluid_surface(position, WATER)

    def lava_surface(self, position: Sequence[float]) -> float | None:
        return self._fluid_surface(position, LAVA)

    def _fluid_surface(self, position: Sequence[float], fluid: int) -> float | None:
        """Find fluid touching the hull, never distant fluid under a cliff.

        At most the hull's draft plus 0.08 below its bottom and its 0.55 body
        height are inspected.  A shore above water therefore cannot hover.
        """
        try:
            x, y, z = _position(tuple(position))
        except (TypeError, ValueError, OverflowError):
            return None
        radius = BOAT_WIDTH * 0.40
        surfaces = []
        for sample_x, sample_z in ((x, z), (x - radius, z - radius),
                                   (x - radius, z + radius),
                                   (x + radius, z - radius), (x + radius, z + radius)):
            bx, bz = math.floor(sample_x), math.floor(sample_z)
            for by in range(math.floor(y - BOAT_DRAFT - 0.08), math.floor(y + BOAT_HEIGHT) + 1):
                if self._block(bx, by, bz) != fluid:
                    continue
                # Only the nearby upper surface supports a hull.  A submerged
                # column applies buoyancy rather than teleporting to its top.
                if self._block(bx, by + 1, bz) == fluid:
                    continue
                surface_method = getattr(self.world, "fluid_surface_y_at", None)
                if callable(surface_method):
                    try:
                        surface = _finite_number(
                            surface_method(sample_x, by, sample_z, fluid),
                            "fluid surface",
                        )
                    except Exception:
                        continue
                    # Source levels and sloped flow share the rendered fluid
                    # surface.  A missing/invalid result from an available
                    # surface API must not become imaginary full-cell water.
                    if not float(by) < surface <= float(by + 1):
                        continue
                else:
                    surface = float(by + 1)
                if y - 0.08 <= surface <= y + BOAT_HEIGHT + 0.45:
                    surfaces.append(surface)
        return max(surfaces) if surfaces else None

    def touches_lava(self, position: Sequence[float]) -> bool:
        """Count actual hull contact, including corners and submerged hulls."""
        try:
            min_x, min_y, min_z, max_x, max_y, max_z = boat_bounds(_position(tuple(position)))
        except (TypeError, ValueError, OverflowError):
            return False
        columns = [(bx, bz)
                   for bx in range(math.floor(min_x + _EPSILON), math.floor(max_x - _EPSILON) + 1)
                   for bz in range(math.floor(min_z + _EPSILON), math.floor(max_z - _EPSILON) + 1)]
        if any(not self._loaded(bx, bz) for bx, bz in columns):
            return False
        overlap_method = getattr(self.world, 'fluid_overlap_fraction', None)
        if callable(overlap_method):
            try:
                overlap = _finite_number(overlap_method(
                    (min_x, min_y - .025, min_z), (max_x, max_y, max_z), LAVA),
                    'lava hull overlap')
                return 0. < overlap <= 1.
            except Exception:
                return False
        for bx in range(math.floor(min_x + _EPSILON), math.floor(max_x - _EPSILON) + 1):
            for bz in range(math.floor(min_z + _EPSILON), math.floor(max_z - _EPSILON) + 1):
                for by in range(math.floor(min_y - .025), math.floor(max_y - _EPSILON) + 1):
                    if self._block(bx, by, bz) != LAVA:
                        continue
                    surface_method = getattr(self.world, 'fluid_surface_y_at', None)
                    if callable(surface_method):
                        try:
                            left, right = max(min_x, bx) + _EPSILON, min(max_x, bx + 1.) - _EPSILON
                            back, front = max(min_z, bz) + _EPSILON, min(max_z, bz + 1.) - _EPSILON
                            surface = max(_finite_number(surface_method(sx, by, sz, LAVA),
                                                         'lava surface')
                                          for sx, sz in ((left, back), (left, front),
                                                         (right, back), (right, front),
                                                         ((left + right) * .5, (back + front) * .5)))
                        except Exception:
                            continue
                        if not by < surface <= by + 1.:
                            continue
                    else:
                        surface = by + 1.
                    if min_y - .025 < surface and max_y > by + _EPSILON:
                        return True
        return False

    def _move_axis(self, position: Position, axis: int, amount: float,
                   rider_clear: Callable[[Position], bool] | None) -> tuple[Position, bool]:
        if abs(amount) <= _EPSILON:
            return position, False

        def clear(candidate: Position) -> bool:
            if self.collides(candidate):
                return False
            try:
                return rider_clear is None or bool(rider_clear(candidate))
            except Exception:
                return False

        candidate = list(position)
        candidate[axis] += amount
        candidate_tuple = tuple(candidate)
        if clear(candidate_tuple):
            return candidate_tuple, False  # type: ignore[return-value]
        # Resolve close to the actual face rather than losing one complete
        # substep each frame.  Axis separation also permits wall sliding.
        low, high = 0.0, 1.0
        for _ in range(12):
            fraction = (low + high) * 0.5
            candidate[axis] = position[axis] + amount * fraction
            if clear(tuple(candidate)):
                low = fraction
            else:
                high = fraction
        candidate[axis] = position[axis] + amount * low
        return tuple(candidate), True  # type: ignore[return-value]

    def _advance_lava_contact(self, boat: BoatState, position: Position, interval: float) -> None:
        boat.in_lava = self.touches_lava(position)
        if boat.in_lava:
            boat.lava_contact_elapsed = min(BOAT_LAVA_BURN_SECONDS,
                                            boat.lava_contact_elapsed + interval)
            if BOAT_LAVA_BURN_SECONDS - boat.lava_contact_elapsed < _EPSILON:
                boat.lava_contact_elapsed = BOAT_LAVA_BURN_SECONDS

    def step(self, boat: BoatState, dt: float, throttle: float = 0.0,
             steer: float = 0.0,
             rider_clear: Callable[[Position], bool] | None = None,
             pose_clear: Callable[[Position, float], bool] | None = None) -> BoatState:
        """Advance at most 0.1 seconds, subdividing collision motion to 20 ms.

        Positive throttle moves along yaw (zero is +Z); positive steering
        rotates toward +X.  Callers step only active boats; a dimension
        mismatch or an unloaded initial hull freezes safely until it is ready.
        """
        try:
            dt = min(BOAT_MAX_STEP, max(0.0, _finite_number(dt, "boat dt")))
            throttle = max(-1.0, min(1.0, _finite_number(throttle, "boat throttle")))
            steer = max(-1.0, min(1.0, _finite_number(steer, "boat steering")))
            position = _position(tuple(boat.position))
            velocity = _position(tuple(boat.velocity))
            yaw = _finite_number(boat.yaw, "boat yaw") % 360.0
        except (TypeError, ValueError, OverflowError):
            return boat
        if not dt:
            return boat
        active_dimension = getattr(self.world, "dimension", boat.dimension)
        if boat.dimension != active_dimension:
            boat.velocity = (0.0, 0.0, 0.0)
            return boat
        if boat.lava_burned:
            boat.velocity = (0.0, 0.0, 0.0)
            return boat
        if self.collides(position):
            # A new block may pin a hull in place. Loaded lava still burns it;
            # contact queries reject any unloaded part of the hull footprint.
            self._advance_lava_contact(boat, position, dt)
            boat.velocity = (0.0, 0.0, 0.0)
            return boat
        substeps = max(1, math.ceil(dt / _SUBSTEP))
        interval = dt / substeps
        for _ in range(substeps):
            self._advance_lava_contact(boat, position, interval)
            if boat.lava_burned:
                velocity = (0., 0., 0.)
                break
            surface = self.water_surface(position)
            if surface is None:
                surface = self.lava_surface(position)
            afloat = surface is not None
            proposed_yaw = (yaw + steer * (90.0 if afloat else 35.0) * interval) % 360.0
            try:
                if pose_clear is None or pose_clear(position, proposed_yaw):
                    yaw = proposed_yaw
            except Exception:
                pass
            angle = math.radians(yaw)
            vx, vy, vz = velocity
            drag = math.exp(-(1.7 if afloat else 5.0) * interval)
            acceleration = (7.0 if afloat else 3.0) * throttle
            vx = (vx + math.sin(angle) * acceleration * interval) * drag
            vz = (vz + math.cos(angle) * acceleration * interval) * drag
            speed = math.hypot(vx, vz)
            maximum_speed = BOAT_WATER_SPEED if afloat else BOAT_LAND_SPEED
            if speed > maximum_speed:
                vx *= maximum_speed / speed
                vz *= maximum_speed / speed
            settling = False
            if afloat:
                target_y = surface - BOAT_DRAFT
                # A critically damped approach with a small exact settling
                # band avoids permanent bobbing and frame-rate drift.
                difference = target_y - position[1]
                vy += (difference * 32.0 - vy * 10.0) * interval
                vy = max(-4.0, min(4.0, vy))
                if abs(difference) < 0.003 and abs(vy) < 0.06:
                    vy = difference / interval
                    settling = True
            else:
                vy = max(-30.0, vy - 18.0 * interval)
            def occupants_clear(candidate):
                return ((rider_clear is None or rider_clear(candidate))
                        and (pose_clear is None or pose_clear(candidate, yaw)))

            position, blocked_x = self._move_axis(position, 0, vx * interval, occupants_clear)
            position, blocked_z = self._move_axis(position, 2, vz * interval, occupants_clear)
            position, blocked_y = self._move_axis(position, 1, vy * interval, occupants_clear)
            boat.grounded = blocked_y and vy < 0.0
            velocity = (0.0 if blocked_x else vx, 0.0 if blocked_y or settling else vy,
                        0.0 if blocked_z else vz)
        boat.position, boat.velocity, boat.yaw = position, velocity, yaw
        boat.in_water = self.water_surface(position) is not None
        boat.in_lava = self.touches_lava(position)
        return boat


def raycast_boats(boats: Iterable[BoatState], origin: Sequence[float],
                  direction: Sequence[float], max_distance: float = 5.0,
                  dimension: str | None = None) -> tuple[BoatState, float] | None:
    """Return the nearest hull hit along a normalized ray, in world distance."""
    try:
        origin = _position(tuple(origin))
        direction = _position(tuple(direction))
        maximum = max(0.0, _finite_number(max_distance, "ray distance"))
    except (TypeError, ValueError, OverflowError):
        return None
    length = math.sqrt(sum(value * value for value in direction))
    if length < _EPSILON:
        return None
    direction = tuple(value / length for value in direction)
    result = None
    for boat in boats:
        if boat.lava_burned or dimension is not None and boat.dimension != dimension:
            continue
        near, far = 0.0, maximum
        bounds = boat_bounds(boat.position)
        for axis in range(3):
            component = direction[axis]
            if abs(component) < _EPSILON:
                if not bounds[axis] <= origin[axis] <= bounds[axis + 3]:
                    far = -1.0
                    break
                continue
            first = (bounds[axis] - origin[axis]) / component
            second = (bounds[axis + 3] - origin[axis]) / component
            near, far = max(near, min(first, second)), min(far, max(first, second))
            if near > far:
                break
        if near <= far and (result is None or near < result[1]):
            result = (boat, near)
    return result
