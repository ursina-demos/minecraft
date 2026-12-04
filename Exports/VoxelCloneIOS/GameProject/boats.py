"""Player-owned boats, using voxel physics and ordinary player input only.

The fleet is saved atomically together with inventory, so a placed boat has
exactly one owner. Renderer handles and velocities never enter the save.
"""
from __future__ import annotations

import math

from boat_physics import (BOAT_BREAK_HITS, BoatPhysics, BoatState,
                          normalize_boat_save, raycast_boats)
from block_types import LAVA
from boat_passengers import BoatPassengerMixin, SEAT_HEIGHT


class BoatController(BoatPassengerMixin):
    def __init__(self, world, player, *, state=None, status=None):
        self.world, self.player = world, player
        self.physics = BoatPhysics(world)
        self.boats: list[BoatState] = []
        self.ridden_id = None
        self._pending_ride = None
        self._ride_token = None
        self._visuals = {}
        self._oar_phase = 0.0
        self._status = status if callable(status) else lambda *_args: None
        normalized = normalize_boat_save(state)
        if normalized:
            self.boats = [BoatState(record['id'], record['dimension'],
                                    tuple(record['position']), record['yaw'],
                                    hits=record['hits'], passenger=record.get('passenger'),
                                    lava_contact_elapsed=record['lava_contact_elapsed'])
                          for record in normalized['boats']]
            self._pending_ride = normalized.get('ridden_id')
        player._boat_controller = self
        self._init_passengers()

    @property
    def ridden(self):
        return next((boat for boat in self.boats if boat.id == self.ridden_id), None)

    @property
    def is_riding(self):
        return self.ridden is not None

    def snapshot(self):
        self._refresh_passengers()
        if not self.boats:
            return None
        return {'version': 1, 'boats': [boat.to_save() for boat in self.boats],
                'ridden_id': self.ridden_id or self._pending_ride}

    def _token(self):
        return (str(self.world.dimension),
                int(getattr(self.world, 'dimension_revision', 0)),
                int(getattr(self.player, 'respawn_revision', 0)))

    def detach(self):
        boat = self.ridden
        if boat is not None:
            boat.velocity = (0., 0., 0.)
        self.ridden_id = self._pending_ride = None
        self._ride_token = None

    def _seat(self, position):
        boat = self.ridden
        if boat is not None:
            return self.rider_position(boat, position)
        return (position[0], position[1] + SEAT_HEIGHT, position[2] + .35)

    def _player_clear(self, position):
        if not self.world.is_ready_for_player(position[0], position[2]):
            return False
        minimum, maximum = self.player.aabb_at(position)
        return not any(self.player._colliding_boxes(minimum, maximum))

    def _rider_clear(self, position):
        return self._player_clear(self._seat(position))

    def board(self, boat, *, announce=True):
        if (boat not in self.boats or boat.lava_burned
                or str(boat.dimension) != str(self.world.dimension)
                or getattr(self.world, '_pending_player_respawn', None) is not None
                or not bool(getattr(self.player, 'movement_ready', False))
                or not self._player_clear(self.rider_position(boat))):
            return False
        if self.is_riding and self.ridden is not boat:
            return False
        self.player._update_crouch(False)
        self.player.stop_gliding()
        self.ridden_id, self._pending_ride = boat.id, None
        self._ride_token = self._token()
        self._sync_rider(boat)
        if announce:
            self._status('Use WASD or the joystick to steer. Sneak to leave the boat.', 2.6)
        return True

    def restore_ride(self):
        """Wait for normal session streaming, then restore a nearby saved seat."""
        if not self._pending_ride or not bool(getattr(self.player, 'movement_ready', False)):
            return
        boat = next((value for value in self.boats if value.id == self._pending_ride), None)
        if (boat is None or boat.lava_burned or boat.dimension != str(self.world.dimension)
                or getattr(self.world, '_pending_player_respawn', None) is not None):
            self._pending_ride = None
            return
        seat = self.rider_position(boat)
        if math.dist(seat, tuple(float(getattr(self.player, axis)) for axis in 'xyz')) > 2.0:
            self._pending_ride = None
            return
        if self.physics.can_place(boat.position) and self._player_clear(self.rider_position(boat)):
            self.board(boat, announce=False)
        else:
            # Keep the valid placed boat; a changed bank must not trap or
            # teleport the player when an old session is resumed.
            self._pending_ride = None

    def _sync_rider(self, boat):
        self.player.position = self.rider_position(boat)
        self.player.vertical_velocity = 0.
        self.player.fall_distance = 0.
        self.player.grounded = False
        self.player._fall_cushioned = True
        self.player.is_sprinting = self.player.is_diving = False

    def dismount(self):
        boat = self.ridden
        if boat is None:
            return False
        x, y, z = boat.position
        # Prefer a bank at the same height, then water beside the hull. A
        # candidate is checked using the complete standing player AABB.
        offsets = ((1.3, 0), (-1.3, 0), (0, 1.3), (0, -1.3),
                   (1.1, 1.1), (-1.1, -1.1), (1.1, -1.1), (-1.1, 1.1))
        candidates = [(x+dx, y+dy, z+dz) for dy in (1.15, .28)
                      for dx, dz in offsets]
        candidates.append((x, y + .60, z))
        for candidate in candidates:
            if not self._player_clear(candidate):
                continue
            if self.world.get_block(math.floor(candidate[0]), math.floor(candidate[1]),
                                    math.floor(candidate[2])) == LAVA:
                continue
            self.detach()
            self.player.position = candidate
            self.player.vertical_velocity = 0.
            self.player.fall_distance = 0.
            self.player._fall_cushioned = True
            self._status('You left the boat', 1.1)
            return True
        self._status('No room to leave the boat', 1.1)
        return False

    def update_rider(self, dt, *, throttle=0., steer=0., active=True, sneak=False):
        """Return true only when ordinary player movement must be suppressed."""
        self.restore_ride()
        boat = self.ridden
        if boat is None:
            return False
        seat = self.rider_position(boat)
        player_position = tuple(float(getattr(self.player, axis)) for axis in 'xyz')
        if (self._ride_token != self._token()
                or getattr(self.world, '_pending_player_respawn', None) is not None
                or math.dist(seat, player_position) > 2.0):
            self.detach()
            return False
        if boat.lava_burned:
            self.burn(boat)
            return False
        if active and sneak:
            self.dismount()
            return self.is_riding
        if not active:
            boat.velocity = (0., 0., 0.)
            return True
        self.physics.step(boat, dt, throttle=throttle, steer=steer,
                          pose_clear=lambda position, yaw: self._occupants_clear(boat, position, yaw))
        self._sync_rider(boat)
        if boat.lava_burned:
            self.burn(boat)
            return False
        self._refresh_passengers()
        self._oar_phase += abs(throttle) * max(0., min(float(dt), .1)) * 9.
        return True

    def place(self, position, yaw):
        try:
            position, yaw = tuple(map(float, position)), float(yaw)
        except (TypeError, ValueError, OverflowError):
            return None
        if (not math.isfinite(yaw) or len(self.boats) >= 128
                or not self.physics.has_placement_support(position)
                or any(boat.dimension == str(self.world.dimension)
                       and not boat.lava_burned
                       and abs(boat.position[0]-position[0]) < 1.7
                       and abs(boat.position[2]-position[2]) < 1.7
                       and abs(boat.position[1]-position[1]) < .7 for boat in self.boats)):
            return None
        # The frozen iOS Python runtime omits uuid. IDs only identify members
        # of this saved fleet, so choose a free bounded ID without extra stdlib.
        used_ids = {boat.id for boat in self.boats}
        identity = next(f"boat-{value:08x}" for value in range(1, len(used_ids) + 2)
                        if f"boat-{value:08x}" not in used_ids)
        boat = BoatState(identity, str(self.world.dimension), position, yaw % 360.)
        self.boats.append(boat)
        self.capture_nearby_mobs()
        return boat

    def hit(self, boat):
        """Record one attack edge; saturated damage survives a blocked pickup.

        The interaction layer owns press/release and inventory transactions.
        Keeping a fully damaged hull when pickup is blocked prevents item loss;
        freeing inventory space lets the next interaction finish that pickup.
        """
        if (boat not in self.boats or boat.lava_burned
                or boat.dimension != str(self.world.dimension)):
            return 0
        boat.hits = min(BOAT_BREAK_HITS, boat.hits + 1)
        return boat.hits

    def remove(self, boat):
        if boat not in self.boats or boat.lava_burned:
            return False
        self._refresh_passengers()
        if boat.passenger is not None and boat.id not in self._passengers:
            return False  # Never discard an actor still waiting for its pool/terrain.
        if self.ridden is boat and not self.dismount():
            return False
        self._release_boat_passenger(boat)
        self.boats.remove(boat)
        handle = self._visuals.pop(boat.id, None)
        if handle is not None:
            from ursina import destroy
            destroy(handle)
        return True

    def burn(self, boat):
        """Consume a burned wooden hull without drops or a safe-bank exit.

        A restored passenger whose pool is not ready keeps its identity claim
        in an inert burned record. The next loaded update retries its ordinary
        actor restoration and releases that same actor before deleting it.
        """
        if boat not in self.boats or not boat.lava_burned:
            return False
        if self.ridden_id == boat.id or self._pending_ride == boat.id:
            self.detach()
        boat.velocity = (0., 0., 0.)
        handle = self._visuals.pop(boat.id, None)
        if handle is not None:
            from ursina import destroy
            destroy(handle)
        self._refresh_passengers()
        if boat.passenger is not None and boat.id not in self._passengers:
            return False
        self._release_boat_passenger(boat, reposition=False)
        self.boats.remove(boat)
        return True

    def raycast(self, origin, direction, reach):
        return raycast_boats((boat for boat in self.boats if not boat.lava_burned),
                             origin, direction, reach,
                             dimension=str(self.world.dimension))

    def update_empty_and_visuals(self, dt):
        from ursina import application
        if bool(getattr(application, 'paused', False)):
            return
        self.capture_nearby_mobs()
        for boat in tuple(self.boats):
            active = boat.dimension == str(self.world.dimension)
            loaded = active and self.world.is_ready_for_player(boat.position[0], boat.position[2])
            if boat.lava_burned:
                if loaded:
                    self.burn(boat)
                continue
            if loaded and boat is not self.ridden and boat.id != self._pending_ride:
                self.physics.step(boat, dt, pose_clear=lambda position, yaw: self._occupants_clear(boat, position, yaw))
                if boat.lava_burned:
                    self.burn(boat)
                    continue
            handle = self._visuals.get(boat.id)
            if loaded and handle is None:
                handle = self._visuals[boat.id] = self._make_visual()
            if handle is not None:
                handle.enabled = bool(loaded)
                handle.position, handle.rotation_y = boat.position, boat.yaw
                if boat is self.ridden:
                    for index, oar in enumerate(getattr(handle, 'boat_oars', ())):
                        oar.rotation_y = (-1 if index else 1) * (20 + math.sin(self._oar_phase) * 22)
        self._refresh_passengers()

    @staticmethod
    def _make_visual():
        from boat_visuals import build_boat_visual
        return build_boat_visual()

    def dispose(self):
        from ursina import destroy
        self.detach()
        for boat in self.boats:
            self._release_boat_passenger(boat)
        for handle in self._visuals.values():
            destroy(handle)
        self._visuals.clear()
