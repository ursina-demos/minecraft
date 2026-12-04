"""One persistent mob passenger per hull, with a reserved front player seat.

Actors keep their normal pooled identity, health and ordinary death/drop path.
The boat record only claims that identity; it never creates a second copy of a
natural actor or of the Enderman carried-block ownership ledger.
"""
from __future__ import annotations

import math
import re

from block_types import LAVA


PLAYER_SEAT_FORWARD = .35
MOB_SEAT_FORWARD = -.38
SEAT_HEIGHT = .28
_DIMENSIONS = frozenset(('overworld', 'nether', 'end'))
# Bosses, anchored Shulkers and broad Iron Golems do not fit this little hull.
PASSENGER_SPECIES = frozenset((
    'cow', 'pig', 'sheep', 'chicken', 'wolf', 'cat', 'villager', 'zombie',
    'skeleton', 'creeper', 'enderman', 'piglin', 'zombified_piglin', 'hoglin',
    'zoglin', 'spider', 'magma_cube', 'strider', 'blaze', 'piglin_brute',
    'wither_skeleton', 'silverfish',
))


class _SeatedSpawnPreview:
    """Only a transient spawn probe uses this pose, never a pooled actor."""

    @staticmethod
    def mob_is_passenger(state):
        return True


SEATED_SPAWN_PREVIEW = _SeatedSpawnPreview()


def _number(value, name, maximum):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'boat passenger {name} must be a finite number')
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f'invalid boat passenger {name}') from exc
    if not math.isfinite(result) or not 0 <= result <= maximum:
        raise ValueError(f'invalid boat passenger {name}')
    return result


def normalize_passenger_save(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError('boat passenger must be an object')
    slot = value.get('spawn_slot')
    if type(slot) is not int or not 0 <= slot < 4096:
        raise ValueError('invalid boat passenger pool slot')
    identity = value.get('identity', f'slot-{slot}')
    if not isinstance(identity, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,112}', identity):
        raise ValueError('invalid boat passenger identity')
    species = value.get('species')
    if not isinstance(species, str) or species not in PASSENGER_SPECIES:
        raise ValueError('unsupported boat passenger species')
    health = _number(value.get('health'), 'health', 2048.)
    if health <= 0:
        raise ValueError('a dead mob cannot occupy a boat')
    anger = _number(value.get('anger_remaining', 0.), 'anger', 3600.)
    dynamic = value.get('dynamic_spawn', False)
    if type(dynamic) is not bool:
        raise ValueError('boat passenger spawn kind must be boolean')
    size = value.get('magma_size', 2)
    if type(size) is not int or size not in (1, 2):
        raise ValueError('boat passenger must fit its seat')
    native_key = value.get('native_blueprint_key', species)
    if not isinstance(native_key, str) or native_key not in PASSENGER_SPECIES:
        raise ValueError('invalid boat passenger native species')
    native_dimension = value.get('native_dimension')
    if native_dimension is not None and (not isinstance(native_dimension, str)
                                         or native_dimension not in _DIMENSIONS):
        raise ValueError('invalid boat passenger native dimension')
    return {'identity': identity, 'spawn_slot': slot, 'species': species, 'health': health,
            'anger_remaining': anger, 'dynamic_spawn': dynamic,
            'magma_size': size, 'native_blueprint_key': native_key,
            'native_dimension': native_dimension}


def seat_position(boat, forward, position=None, yaw=None):
    x, y, z = boat.position if position is None else position
    angle = math.radians(boat.yaw if yaw is None else yaw)
    return (x + math.sin(angle) * forward, y + SEAT_HEIGHT,
            z + math.cos(angle) * forward)


class BoatPassengerMixin:
    """BoatController's identity and seating logic; renderer imports stay lazy."""

    def _init_passengers(self):
        self._passengers = {}
        self._restore_passengers()

    def _mob_manager(self):
        return getattr(self.world, 'mob_manager', None)

    def passenger_position(self, boat, position=None, yaw=None):
        return seat_position(boat, MOB_SEAT_FORWARD, position, yaw)

    def rider_position(self, boat, position=None, yaw=None):
        return seat_position(boat, PLAYER_SEAT_FORWARD, position, yaw)

    @staticmethod
    def _passenger_record(state, identity=None):
        return normalize_passenger_save({
            'identity': identity or f'slot-{state.spawn_slot}',
            'spawn_slot': state.spawn_slot, 'species': state.blueprint.key,
            'health': state.health,
            'anger_remaining': max(0., float(getattr(state, 'anger_remaining', 0.))),
            'dynamic_spawn': bool(getattr(state, 'dynamic_spawn', False)),
            'magma_size': (int(getattr(state, 'magma_size', 2))
                           if state.blueprint.key == 'magma_cube' else 2),
            'native_blueprint_key': getattr(state, 'native_blueprint_key', None) or state.blueprint.key,
            'native_dimension': getattr(state, 'native_dimension', None),
        })

    def _passenger_boat(self, state):
        identity = getattr(state, '_boat_passenger_id', None)
        binding = self._passengers.get(identity)
        if (getattr(state, '_boat_passenger_controller', None) is not self
                or binding is None or binding[0] is not state):
            return None
        boat = next((boat for boat in self.boats if boat.id == identity), None)
        if (boat is None or binding[1] != getattr(state, 'generation', 0)
                or state.health <= 0 or bool(getattr(state, 'death_started', False))):
            self.release_mob(state, reposition=False)
            return None
        return boat

    def mob_is_passenger(self, state):
        # Disabled passengers in another dimension still own their pool slot.
        return self._passenger_boat(state) is not None

    def _set_passenger_pose(self, state, seated):
        setter = getattr(self._mob_manager(), '_set_boat_passenger_pose', None)
        if callable(setter):
            setter(state, bool(seated))

    def _bind_passenger(self, boat, state, *, restoring=False):
        owner = getattr(state, '_boat_passenger_controller', None)
        if owner is not None and owner is not self:
            return False
        if self.mob_is_passenger(state):
            return False
        previous = boat.passenger
        self._passengers[boat.id] = (state, getattr(state, 'generation', 0))
        state._boat_passenger_controller = self
        state._boat_passenger_id = boat.id
        identity = previous['identity'] if previous is not None else boat.id + ':mob'
        boat.passenger = self._passenger_record(state, identity)
        self._set_passenger_pose(state, True)
        if not restoring and not self._passenger_clear(boat):
            self._passengers.pop(boat.id, None)
            state._boat_passenger_controller = state._boat_passenger_id = None
            boat.passenger = previous
            self._set_passenger_pose(state, False)
            return False
        self.sync_mob_passenger(state)
        return True

    def sync_mob_passenger(self, state):
        boat = self._passenger_boat(state)
        if boat is None:
            return False
        seat = self.passenger_position(boat)
        loaded = (boat.dimension == str(self.world.dimension)
                  and self.world.is_ready_for_player(boat.position[0], boat.position[2])
                  and self._passenger_clear(boat))
        state.entity.position = seat
        state.entity.rotation_y = boat.yaw
        state.entity.enabled = bool(loaded)
        state.resident_dimension = boat.dimension
        state.pending_dimension = None
        state.portal_exit_position = None
        state.stored_position = seat
        state.preserve_on_respawn = True
        state.target_feet_y = seat[1]
        state.desired_yaw = boat.yaw
        state.moving = False
        state.walk_amount = 0.
        state.hop_remaining = 0.
        state.portal_contact_elapsed = 0.
        self._set_passenger_pose(state, True)
        boat.passenger = self._passenger_record(state, boat.passenger['identity'])
        return True

    def _restore_passengers(self):
        manager = self._mob_manager()
        if manager is None:
            return
        for boat in self.boats:
            record = boat.passenger
            if record is None or boat.id in self._passengers:
                continue
            pool = getattr(manager, 'mobs', ())
            # Runtime slots are allocated afresh each launch. Their old index
            # is not a claim on an unrelated actor allocated in this session.
            state = (None if record['dynamic_spawn'] else
                     next((value for value in pool
                           if value.spawn_slot == record['spawn_slot']
                           and not bool(getattr(value, 'dynamic_spawn', False))), None))
            if state is None:
                if (boat.dimension != str(self.world.dimension)
                        or not self.world.is_ready_for_player(boat.position[0], boat.position[2])):
                    continue
                spawn = getattr(manager, '_spawn_runtime_mob', None)
                if not callable(spawn):
                    continue
                state = spawn(record['species'], self.passenger_position(boat),
                              magma_size=record['magma_size'], yaw=boat.yaw,
                              avoid_mobs=False, seated=True)
                if state is None:
                    continue  # Keep the durable claim if streaming/pool is busy.
            if getattr(state, '_boat_passenger_controller', None) is not None:
                continue
            if state.blueprint.key != record['species']:
                setter = getattr(manager, '_apply_species_visual', None)
                if not callable(setter):
                    continue
                setter(state, record['species'])
            state.health = min(float(record['health']), float(state.blueprint.max_health))
            state.anger_remaining = record['anger_remaining']
            state.magma_size = record['magma_size']
            state.native_blueprint_key = record['native_blueprint_key']
            state.native_dimension = record['native_dimension']
            state.death_started = False
            state.drop_emitted = False
            state.pending_drop = None
            state.resident_dimension = boat.dimension
            state.pending_dimension = None
            state.portal_exit_position = None
            self._bind_passenger(boat, state, restoring=True)

    def _refresh_passengers(self):
        self._restore_passengers()
        for state, _generation in tuple(self._passengers.values()):
            self.sync_mob_passenger(state)

    def _passenger_clear(self, boat, position=None, yaw=None):
        binding = self._passengers.get(boat.id)
        if binding is None:
            return True
        state = binding[0]
        if not self.mob_is_passenger(state):
            return True
        checker = getattr(self._mob_manager(), '_mob_position_clear', None)
        return bool(callable(checker) and checker(
            state, self.passenger_position(boat, position, yaw),
            yaw=boat.yaw if yaw is None else yaw))

    def _occupants_clear(self, boat, position, yaw):
        return (self._passenger_clear(boat, position, yaw)
                and (self.ridden is not boat or self._player_clear(
                    self.rider_position(boat, position, yaw))))

    def _capture_path_clear(self, boat, state):
        manager = self._mob_manager()
        checker = getattr(manager, '_mob_position_clear', None)
        if not callable(checker):
            return False
        origin = tuple(map(float, state.entity.position))
        target = self.passenger_position(boat)
        steps = max(1, math.ceil(math.dist(origin, target) / .2))
        return all(checker(state, tuple(origin[axis] + (target[axis] - origin[axis]) * index / steps
                                        for axis in range(3)), yaw=boat.yaw)
                   for index in range(1, steps + 1))

    def capture_nearby_mobs(self, candidate=None):
        if candidate is None:
            self._refresh_passengers()
        manager = self._mob_manager()
        if manager is None:
            return 0
        captured = 0
        for boat in self.boats:
            if (boat.lava_burned or boat.passenger is not None
                    or boat.dimension != str(self.world.dimension)
                    or not self.world.is_ready_for_player(boat.position[0], boat.position[2])):
                continue
            candidates = []
            for state in (getattr(manager, 'mobs', ()) if candidate is None else (candidate,)):
                if (not state.entity.enabled or state.health <= 0 or state.death_started
                        or state.blueprint.key not in PASSENGER_SPECIES
                        or getattr(state, '_boat_passenger_controller', None) is not None
                        or state.pending_dimension is not None
                        or state.resident_dimension != boat.dimension
                        or bool(getattr(getattr(state, 'piglin_barter', None), 'active', False))
                        or state.blueprint.key == 'magma_cube' and state.magma_size > 2):
                    continue
                extent = getattr(manager, '_mob_horizontal_half_extents', None)
                half_x, half_z = extent(state) if callable(extent) else (.3, .3)
                if max(half_x, half_z) > .68:
                    continue
                dx = float(state.entity.x) - boat.position[0]
                dz = float(state.entity.z) - boat.position[2]
                angle = math.radians(boat.yaw)
                local_x = dx * math.cos(angle) - dz * math.sin(angle)
                local_z = dx * math.sin(angle) + dz * math.cos(angle)
                if (abs(local_x) > .675 + max(half_x, half_z)
                        or abs(local_z) > .85 + max(half_x, half_z)
                        or abs(float(state.entity.y) - boat.position[1]) > .8):
                    continue
                if self._capture_path_clear(boat, state):
                    candidates.append((dx * dx + dz * dz, state.spawn_slot, state))
            if candidates and self._bind_passenger(boat, min(candidates, key=lambda value: value[:2])[2]):
                captured += 1
        return captured

    def release_mob(self, state, *, reposition=True):
        identity = getattr(state, '_boat_passenger_id', None)
        binding = self._passengers.get(identity)
        if binding is None or binding[0] is not state:
            return False
        boat = next((value for value in self.boats if value.id == identity), None)
        same_generation = binding[1] == getattr(state, 'generation', 0)
        self._passengers.pop(identity, None)
        if boat is not None:
            boat.passenger = None
        if getattr(state, '_boat_passenger_controller', None) is self:
            state._boat_passenger_controller = None
            state._boat_passenger_id = None
        if not same_generation:
            # A recycled pool object is a different actor. Never reposition it.
            return True
        self._set_passenger_pose(state, False)
        if (reposition and boat is not None and state.health > 0
                and not state.death_started and boat.dimension == str(self.world.dimension)):
            manager = self._mob_manager()
            checker = getattr(manager, '_mob_position_clear', None)
            x, y, z = boat.position
            for dx, dz in ((1.3, 0), (-1.3, 0), (0, 1.3), (0, -1.3), (0, 0)):
                candidate = (x + dx, y + .28, z + dz)
                if (self.world.is_ready_for_player(candidate[0], candidate[2])
                        and self.world.get_block(math.floor(candidate[0]), math.floor(candidate[1]),
                                                 math.floor(candidate[2])) != LAVA
                        and callable(checker) and checker(state, candidate)):
                    state.entity.position = candidate
                    state.target_feet_y = candidate[1]
                    break
        state.stored_position = tuple(map(float, state.entity.position))
        # Keeping this flag lets a released actor in an unloaded/parked
        # dimension resume as that same living actor, without resetting HP.
        state.preserve_on_respawn = True
        state.portal_contact_elapsed = 0.
        return True

    def _release_boat_passenger(self, boat, *, reposition=True):
        binding = self._passengers.get(boat.id)
        if binding is not None:
            self.release_mob(binding[0], reposition=reposition)
        boat.passenger = None
