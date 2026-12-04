"""Collider-free first-person movement using compact voxel AABB queries.

The player is a single invisible Entity.  Terrain has no Panda3D colliders;
movement checks only the handful of integer voxels overlapped by the proposed
AABB, independently on X, Z, and Y.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import TYPE_CHECKING, Callable, Sequence

from ursina import Entity, Vec3, application, camera, held_keys, mouse, time

from block_types import COBWEB, FIRE, LAVA, MAGMA_BLOCK, VILLAGE_LADDER, WATER
from mouse_capture import MouseCapture
from player_collision import player_collision_boxes
from settings import (
    CAMERA_FOV,
    COLLISION_EPSILON,
    COLLISION_SUBSTEP,
    GRAVITY,
    JUMP_SPEED,
    MAX_FRAME_DT,
    PLAYER_EYE_HEIGHT,
    PLAYER_HEIGHT,
    PLAYER_MOUSE_SENSITIVITY,
    PLAYER_SPEED,
    PLAYER_SPRINT_MULTIPLIER,
    PLAYER_WIDTH,
)
from voxel_raycast import aabb_intersects_block

if TYPE_CHECKING:
    from world import VoxelWorld


SPRINT_FOV_BONUS = 9.0
SPRINT_FOV_RESPONSE = 7.5
ZOOM_FOV = 30.0
SNEAK_SPEED_MULTIPLIER = 0.30
SNEAK_HEIGHT_REDUCTION = 0.30
SNEAK_EYE_REDUCTION = 0.35
WATER_DIVE_SPEED = 2.4
LAVA_DIVE_SPEED = 1.5
WATER_MOVE_MULTIPLIER = 0.62
LAVA_MOVE_MULTIPLIER = 0.38
WATER_CURRENT_SPEED = 1.45
LAVA_CURRENT_SPEED = 0.72
WATER_VERTICAL_RESPONSE = 5.8
LAVA_VERTICAL_RESPONSE = 3.2
WATER_SWIM_ACCELERATION = 8.5
LAVA_SWIM_ACCELERATION = 4.2
WATER_MAX_RISE_SPEED = 3.8
LIQUID_EXIT_MAX_RISE = 0.5
GROUND_STEP_MAX_RISE = 0.5
WATER_EXIT_MAX_RISE = LIQUID_EXIT_MAX_RISE  # Compatibility with earlier callers.
LAVA_MAX_RISE_SPEED = 2.2
LIQUID_MAX_SINK_SPEED = -3.0
LAVA_CONTACT_DAMAGE = 4
LAVA_DAMAGE_INTERVAL = 0.5
LAVA_FIRE_SECONDS = 8.0
FIRE_DAMAGE = 1
FIRE_DAMAGE_INTERVAL = 1.0
LADDER_CLIMB_SPEED = 3.2
LADDER_MAX_SLIDE_SPEED = 2.4
# Front of the lowest-profile ladder rung, measured from the far cell edge.
LADDER_MODEL_PLANE = 1.0 - 0.14
LADDER_CONTACT_EPSILON = 4.0 * COLLISION_EPSILON
MAGMA_CONTACT_DAMAGE = 1
MAGMA_DAMAGE_INTERVAL = 0.5
COBWEB_MOVE_MULTIPLIER = 0.25
COBWEB_GRAVITY_MULTIPLIER = 0.10
COBWEB_MAX_FALL_SPEED = 0.40
COBWEB_MAX_RISE_SPEED = 0.50
LEVITATION_RISE_SPEED = 1.0
LEVITATION_RESPONSE = 4.5
ELYTRA_MAX_HORIZONTAL_SPEED = 32.0
ELYTRA_MAX_DIVE_SPEED = 24.0
ELYTRA_MAX_CLIMB_SPEED = 12.0
ELYTRA_DURABILITY_INTERVAL = 1.0
VOID_DAMAGE_Y = -16.0
VOID_DAMAGE = 4
VOID_DAMAGE_INTERVAL = 0.5


@dataclass(frozen=True, slots=True)
class PlayerFluidState:
    """Public, renderer-independent snapshot of the player's liquid contact."""

    water_overlap: float = 0.0
    lava_overlap: float = 0.0
    current: tuple[float, float, float] = (0.0, 0.0, 0.0)

    @property
    def immersed(self) -> bool:
        return max(self.water_overlap, self.lava_overlap) > 1e-6

    @property
    def dominant_fluid(self) -> int | None:
        if not self.immersed:
            return None
        return WATER if self.water_overlap >= self.lava_overlap else LAVA

    @property
    def overlap(self) -> float:
        return max(self.water_overlap, self.lava_overlap)


class VoxelPlayer(Entity):
    """First-person controller whose position is the center of its feet."""

    def __init__(
        self,
        world: VoxelWorld,
        position: Sequence[float],
        *,
        width: float = PLAYER_WIDTH,
        height: float = PLAYER_HEIGHT,
        eye_height: float = PLAYER_EYE_HEIGHT,
        speed: float = PLAYER_SPEED,
        base_fov: float = CAMERA_FOV,
        sprint_fov_bonus: float = SPRINT_FOV_BONUS,
        sprint_fov_response: float = SPRINT_FOV_RESPONSE,
        zoom_allowed: Callable[[], bool] | None = None,
        preserve_glide_while_streaming: bool = False,
    ) -> None:
        super().__init__(
            name="voxel_player",
            position=Vec3(*map(float, position)),
            model=None,
            collider=None,
        )
        self.world = world
        self._preserve_glide_while_streaming = preserve_glide_while_streaming
        self.width = float(width)
        self.height = float(height)
        self.eye_height = float(eye_height)
        self._standing_height = self.height
        self._standing_eye_height = self.eye_height
        self._sneak_height = self.height - min(SNEAK_HEIGHT_REDUCTION, self.height * 0.25)
        self._sneak_eye_height = min(
            self._sneak_height - 0.05,
            self.eye_height - min(SNEAK_EYE_REDUCTION, self.eye_height * 0.5),
        )
        self.is_sneaking = False
        self.is_diving = False
        self.speed = float(speed)
        self.sprint_multiplier = float(PLAYER_SPRINT_MULTIPLIER)
        self.mouse_sensitivity = float(PLAYER_MOUSE_SENSITIVITY)
        self.base_fov = float(base_fov)
        self.sprint_fov_bonus = max(0.0, float(sprint_fov_bonus))
        self.sprint_fov_response = max(0.0, float(sprint_fov_response))
        self.is_sprinting = False
        self.is_zooming = False
        self._zoom_key_down = False
        self._unzoomed_fov = self.base_fov
        self._mouse_look_ready = False
        self._zoom_allowed = zoom_allowed
        self.vertical_velocity = 0.0
        self.grounded = False
        self.movement_ready = False
        self.pitch = 0.0
        self.fall_distance = 0.0
        self._fall_cushioned = False
        self._damage_handler: Callable[..., None] | None = None
        self._fire_state_handler: Callable[[bool, float], None] | None = None
        self.fluid_state = PlayerFluidState()
        self._fire_seconds_remaining = 0.0
        self._fire_damage_elapsed = 0.0
        self._lava_damage_elapsed = 0.0
        self._was_in_lava = False
        self._ladder_contact = False
        self._ladder_climb_engaged = False
        self._magma_damage_elapsed = 0.0
        self._was_on_magma = False
        self._respawn_revision = 0
        self.levitation_remaining = 0.0
        self.levitation_amplifier = 0
        self._equipment_inventory = None
        self._gliding = False
        self._glide_velocity = (0.0, 0.0)
        self._elytra_wear_elapsed = 0.0
        self._void_damage_elapsed = 0.0
        self._boat_controller = None
        self._movement_dimension = getattr(world, "dimension", None)
        self._movement_dimension_revision = getattr(world, "dimension_revision", 0)
        self._mouse_capture = MouseCapture(
            mouse, lambda: getattr(application.base, "win", None)
        )

        camera.parent = self
        camera.position = Vec3(0.0, self.eye_height, 0.0)
        camera.rotation = Vec3(0.0, 0.0, 0.0)
        camera.fov = self.base_fov
        self.set_mouse_locked(True)

    def set_damage_handler(self, handler: Callable[..., None] | None) -> None:
        """Connect survival damage without coupling movement to the UI layer."""

        self._damage_handler = handler

    def bind_inventory(self, inventory: object) -> None:
        """Use the same authoritative equipped items as interaction and the HUD."""

        self._equipment_inventory = inventory
        if not self._has_usable_elytra():
            self.stop_gliding()

    @property
    def is_levitating(self) -> bool:
        return self.levitation_remaining > 1e-6

    def apply_levitation(self, seconds: float = 10.0, amplifier: int = 0) -> bool:
        """Apply a shulker's timed upward force through ordinary voxel collisions."""

        try:
            duration = float(seconds)
            strength = int(amplifier)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(duration) or duration <= 0.0:
            return False
        was_active = self.is_levitating
        self.levitation_remaining = max(self.levitation_remaining, min(600.0, duration))
        self.levitation_amplifier = max(
            self.levitation_amplifier if was_active else 0,
            max(0, min(9, strength)),
        )
        self.fall_distance = 0.0
        self._fall_cushioned = True
        self.stop_gliding()
        return True

    def clear_status_effects(self) -> bool:
        """Milk and life/dimension transitions clear transient potion effects."""

        changed = self.is_levitating
        self.levitation_remaining = 0.0
        self.levitation_amplifier = 0
        if changed:
            self.fall_distance = 0.0
            self._fall_cushioned = False
        return changed

    @property
    def is_gliding(self) -> bool:
        return bool(self._gliding)

    def _has_usable_elytra(self) -> bool:
        getter = getattr(self._equipment_inventory, "equipment_slot", None)
        if not callable(getter):
            return False
        stack = getter("chest")
        return bool(
            stack is not None and getattr(stack, "item", None) == "elytra"
            and getattr(stack, "remaining_durability", 0) > 0
        )

    def start_gliding(self) -> bool:
        """An explicit Space press during a dry fall opens the equipped Elytra."""

        if (self.is_gliding or not self.movement_ready or self.grounded
                or self.vertical_velocity >= -0.05 or self.is_levitating
                or self.sample_fluid_state().immersed or self.in_cobweb
                or self._touches_ladder() or not self._has_usable_elytra()):
            return False
        self._gliding = True
        forward = self.forward
        self._glide_velocity = (
            float(forward.x) * self.speed, float(forward.z) * self.speed,
        )
        self.fall_distance = 0.0
        self._fall_cushioned = False
        return True

    def stop_gliding(self) -> bool:
        changed = self.is_gliding
        self._gliding = False
        self._glide_velocity = (0.0, 0.0)
        return changed

    def _update_glide_velocity(self, dt: float) -> None:
        """Convert descent and stored forward speed into lift, with bounded drag.

        Pitch controls the exchange: diving gains speed, then looking upward
        spends that speed on a short climb. No input supplies sustained lift.
        The resulting displacement goes through the same AABB substeps as a
        normal jump or fall, including solid walls and ceilings.
        """

        vx, vz = self._glide_velocity
        pitch = math.radians(max(-89.0, min(89.0, float(self.pitch))))
        forward = self.forward
        look_x, look_z = float(forward.x), float(forward.z)
        horizontal = math.hypot(vx, vz)
        lift = math.cos(pitch) ** 2
        self.vertical_velocity += (-GRAVITY + GRAVITY * 0.75 * lift) * dt
        if self.vertical_velocity < 0.0:
            transfer = -self.vertical_velocity * lift * min(1.0, 2.0 * dt)
            self.vertical_velocity += transfer
            vx += look_x * transfer
            vz += look_z * transfer
        if pitch < 0.0:
            climb = horizontal * -math.sin(pitch) * 0.8 * dt
            self.vertical_velocity += climb * 3.2
            vx -= look_x * climb
            vz -= look_z * climb
        alignment = min(1.0, 2.0 * dt)
        vx += (look_x * horizontal - vx) * alignment
        vz += (look_z * horizontal - vz) * alignment
        drag = math.exp(-0.20 * dt)
        vx *= drag
        vz *= drag
        horizontal = math.hypot(vx, vz)
        if horizontal > ELYTRA_MAX_HORIZONTAL_SPEED:
            scale = ELYTRA_MAX_HORIZONTAL_SPEED / horizontal
            vx *= scale
            vz *= scale
        self._glide_velocity = vx, vz
        self.vertical_velocity = max(
            -ELYTRA_MAX_DIVE_SPEED,
            min(ELYTRA_MAX_CLIMB_SPEED, self.vertical_velocity * math.exp(-0.4 * dt)),
        )

    def _update_elytra_wear(self, dt: float) -> None:
        if not self.is_gliding:
            return
        if not self._has_usable_elytra():
            self.stop_gliding()
            return
        self._elytra_wear_elapsed += dt
        wear = int((self._elytra_wear_elapsed + 1e-9) / ELYTRA_DURABILITY_INTERVAL)
        if wear <= 0:
            return
        self._elytra_wear_elapsed -= wear * ELYTRA_DURABILITY_INTERVAL
        damage = getattr(self._equipment_inventory, "damage_equipment", None)
        if callable(damage):
            damage("chest", wear)
        if not self._has_usable_elytra():
            self.stop_gliding()

    def _update_void_damage(self, dt: float) -> bool:
        """Return false when a void damage callback moved or respawned the player."""

        dimension = getattr(self.world, "dimension", None)
        if dimension != "end" or float(self.y) >= VOID_DAMAGE_Y:
            self._void_damage_elapsed = 0.0
            return True
        token = self._movement_lifecycle_token()
        self._void_damage_elapsed += dt
        while self._void_damage_elapsed + 1e-9 >= VOID_DAMAGE_INTERVAL:
            self._void_damage_elapsed -= VOID_DAMAGE_INTERVAL
            self._deal_environment_damage(VOID_DAMAGE, "void")
            if self._movement_lifecycle_token() != token:
                return False
        return True

    def _movement_lifecycle_token(self) -> tuple[object, object, object]:
        return (self._respawn_revision, getattr(self.world, "dimension", None),
                getattr(self.world, "dimension_revision", 0))

    def set_fire_state_handler(
        self,
        handler: Callable[[bool, float], None] | None,
    ) -> None:
        """Connect an optional HUD/audio observer to the public fire lifecycle."""

        self._fire_state_handler = handler
        self._notify_fire_state()

    @property
    def in_water(self) -> bool:
        return self.fluid_state.water_overlap > 1e-6

    @property
    def in_lava(self) -> bool:
        return self.fluid_state.lava_overlap > 1e-6

    @property
    def in_fluid(self) -> bool:
        return self.fluid_state.immersed

    @property
    def is_swimming(self) -> bool:
        return self.in_water

    @property
    def on_ladder(self) -> bool:
        """Whether the player's body currently touches a ladder plane."""

        return bool(self._ladder_contact)

    @property
    def in_cobweb(self) -> bool:
        """Whether any part of the body overlaps a nonsolid web cell."""

        return self._touches_cobweb()

    @property
    def respawn_revision(self) -> int:
        """Monotonic token identifying the player's current life."""

        return int(self._respawn_revision)

    @property
    def is_burning(self) -> bool:
        return self._fire_seconds_remaining > 1e-6

    @property
    def fire_seconds_remaining(self) -> float:
        return max(0.0, float(self._fire_seconds_remaining))

    def set_on_fire(self, duration: float = LAVA_FIRE_SECONDS) -> bool:
        """Ignite or extend the player's post-contact burn duration."""

        previous = self.is_burning
        self._fire_seconds_remaining = max(
            self._fire_seconds_remaining,
            max(0.0, float(duration)),
        )
        changed = self.is_burning and not previous
        if changed:
            self._fire_damage_elapsed = 0.0
            self._notify_fire_state()
        return changed

    def extinguish(self) -> bool:
        """Immediately clear fire and pending periodic fire damage."""

        if not self.is_burning:
            self._fire_seconds_remaining = 0.0
            self._fire_damage_elapsed = 0.0
            return False
        self._fire_seconds_remaining = 0.0
        self._fire_damage_elapsed = 0.0
        self._notify_fire_state()
        return True

    def reset_after_respawn(self) -> None:
        """Clear transient movement and environmental damage after death.

        The UI owns health and destination selection, while the player owns
        the timers which drive lava contact and continued fire damage.  Keeping
        that reset here prevents respawn code from reaching into those private
        clocks and guarantees the fire observer sees a final cleared state.
        """

        # Environmental damage callbacks may synchronously respawn the player
        # while ``update`` is still on the stack.  Advancing this token lets the
        # interrupted frame discard every pre-death fluid/movement snapshot.
        boats = getattr(self, "_boat_controller", None)
        if boats is not None:
            boats.detach()
        self._respawn_revision += 1
        self.vertical_velocity = 0.0
        self.grounded = False
        self.fall_distance = 0.0
        self._fall_cushioned = False
        self.fluid_state = PlayerFluidState()
        self._fire_seconds_remaining = 0.0
        self._fire_damage_elapsed = 0.0
        self._lava_damage_elapsed = 0.0
        self._was_in_lava = False
        self._ladder_contact = False
        self._ladder_climb_engaged = False
        self._magma_damage_elapsed = 0.0
        self._was_on_magma = False
        self.clear_status_effects()
        self.stop_gliding()
        self._elytra_wear_elapsed = 0.0
        self._void_damage_elapsed = 0.0
        self._movement_dimension = getattr(self.world, "dimension", None)
        self._movement_dimension_revision = getattr(self.world, "dimension_revision", 0)
        # Notify unconditionally: a HUD may still show fire if it missed an
        # earlier lifecycle callback, even when the logical timer is already 0.
        self._notify_fire_state()
        self.is_diving = False
        self.is_sprinting = False
        self._update_crouch(False)
        self.reset_camera_fov()

    def apply_impulse(
        self,
        impulse: Sequence[float],
        *,
        horizontal_seconds: float = 0.12,
    ) -> bool:
        """Apply collision-safe explosion impulse to movement state."""

        vector = self._vector_tuple(impulse)
        try:
            duration = float(horizontal_seconds)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(duration):
            return False
        duration = max(0.0, min(0.25, duration))
        before = (
            float(self.x),
            float(self.z),
            float(self.vertical_velocity),
        )
        displacement_x = vector[0] * duration
        displacement_z = vector[2] * duration
        largest = max(abs(displacement_x), abs(displacement_z))
        substeps = max(1, math.ceil(largest / COLLISION_SUBSTEP))
        for _ in range(substeps):
            self._move_axis(0, displacement_x / substeps, step_seconds=duration / substeps)
            self._move_axis(2, displacement_z / substeps, step_seconds=duration / substeps)
        if abs(vector[1]) > 1e-12:
            self.vertical_velocity = max(
                -16.0,
                min(16.0, float(self.vertical_velocity) + vector[1]),
            )
            if vector[1] > 0.0:
                self.grounded = False
        if self.in_cobweb:
            self._limit_cobweb_velocity()
        after = (
            float(self.x),
            float(self.z),
            float(self.vertical_velocity),
        )
        return any(abs(after[index] - before[index]) > 1e-9 for index in range(3))

    def input(self, key: str) -> None:
        if key == "escape":
            self.set_mouse_locked(not self._mouse_capture.requested)
        elif key == "c":
            self._zoom_key_down = self._zoom_input_available()
            self._set_zooming(self._zoom_key_down)
        elif key == "c up":
            self._zoom_key_down = False
            self._set_zooming(False)
        elif key == "space" and bool(mouse.locked) and self.movement_ready:
            boats = getattr(self, "_boat_controller", None)
            if boats is not None and boats.is_riding:
                return
            state = self.sample_fluid_state()
            if state.immersed:
                if self._modifier_held("shift"):
                    return
                rise_speed = (
                    LAVA_MAX_RISE_SPEED
                    if state.dominant_fluid == LAVA
                    else WATER_MAX_RISE_SPEED
                )
                self.vertical_velocity = max(self.vertical_velocity, rise_speed * 0.62)
                self.grounded = False
            elif self._touches_ladder():
                self._ladder_contact = True
                self._ladder_climb_engaged = True
                self.vertical_velocity = max(
                    self.vertical_velocity,
                    LADDER_CLIMB_SPEED,
                )
                self.grounded = False
                self.fall_distance = 0.0
            elif self.grounded:
                self.vertical_velocity = JUMP_SPEED
                self.grounded = False
            else:
                self.start_gliding()
        elif key == "f5":
            self.world.save_now()

    def update(self) -> None:
        self._update_mouse_look()
        frame_dt = max(0.0, min(float(time.dt), 0.25))
        dt = min(frame_dt, MAX_FRAME_DT)
        dimension = getattr(self.world, "dimension", None)
        dimension_revision = getattr(self.world, "dimension_revision", 0)
        if (dimension != self._movement_dimension
                or dimension_revision != self._movement_dimension_revision):
            boats = getattr(self, "_boat_controller", None)
            if boats is not None and boats.is_riding:
                boats.detach()
            self.clear_status_effects()
            self.stop_gliding()
            self._void_damage_elapsed = 0.0
            self.vertical_velocity = 0.0
            self.fall_distance = 0.0
            self._fall_cushioned = False
            self._ladder_contact = False
            self._ladder_climb_engaged = False
            self._movement_dimension = dimension
            self._movement_dimension_revision = dimension_revision
        self.levitation_remaining = max(0.0, self.levitation_remaining - frame_dt)
        if not self.is_levitating:
            self.levitation_amplifier = 0
        if not self._update_void_damage(frame_dt):
            return
        respawn_pending = getattr(self.world, "_pending_player_respawn", None) is not None
        self.movement_ready = bool(
            not respawn_pending
            and self.world.is_ready_for_player(self.x, self.z)
        )
        self._update_zoom()
        if not self.movement_ready:
            # Do not fall into an unloaded chunk while streaming catches up.
            if self.is_gliding and self._preserve_glide_while_streaming:
                return
            self.vertical_velocity = 0.0
            self.stop_gliding()
            self.is_sprinting = False
            self.is_diving = False
            self._ladder_contact = False
            self._ladder_climb_engaged = False
            self._magma_damage_elapsed = 0.0
            self._was_on_magma = False
            self._update_sprint_fov(dt, False)
            self._update_fire_lifecycle(frame_dt, PlayerFluidState(), world_fire_contact=False)
            return

        if dt <= 0.0:
            return

        if bool(mouse.locked):
            input_x = float(held_keys["d"] - held_keys["a"])
            input_z = float(held_keys["w"] - held_keys["s"])
        else:
            input_x = 0.0
            input_z = 0.0
        input_length = math.hypot(input_x, input_z)
        if input_length > 1.0:
            input_x /= input_length
            input_z /= input_length

        boats = getattr(self, "_boat_controller", None)
        if boats is not None and boats.update_rider(
                dt, throttle=input_z, steer=input_x,
                active=bool(mouse.locked) and not bool(getattr(application, "paused", False)),
                sneak=self._modifier_held("shift")):
            self.is_sprinting = self.is_diving = False
            self._update_sprint_fov(dt, False)
            self.fluid_state = self.sample_fluid_state()
            self._update_fire_lifecycle(frame_dt, self.fluid_state)
            return

        # The player Entity carries yaw only, so forward/right are horizontal.
        forward = self.forward
        right = self.right
        move_x = right.x * input_x + forward.x * input_z
        move_z = right.z * input_x + forward.z * input_z
        move_length = math.hypot(move_x, move_z)
        if move_length > 1e-12:
            move_x /= move_length
            move_z /= move_length

        state = self.sample_fluid_state()
        shift_key = bool(mouse.locked) and self._modifier_held("shift")
        previous_height = self.height
        self._update_crouch(shift_key and not state.immersed)
        if self.height != previous_height:
            state = self.sample_fluid_state()
        self.is_diving = bool(shift_key and state.immersed)
        sprint_key = bool(mouse.locked) and (
            self._modifier_held("control") or self._modifier_held("alt")
        )
        self.is_sprinting = bool(
            sprint_key and input_length > 1e-6
            and not self.is_sneaking and not self.is_diving
        )
        self._update_sprint_fov(dt, self.is_sprinting)
        self.fluid_state = state
        environment_token = self._movement_lifecycle_token()
        self._update_fire_lifecycle(frame_dt, state)
        if self._movement_lifecycle_token() != environment_token:
            return
        ladder_contact = bool(not state.immersed and self._touches_ladder())
        self._ladder_contact = ladder_contact
        if not ladder_contact:
            self._ladder_climb_engaged = False
        if state.immersed or ladder_contact or self.in_cobweb or self.is_levitating:
            self.stop_gliding()
        self._update_elytra_wear(frame_dt)

        speed_multiplier = self.sprint_multiplier if self.is_sprinting else 1.0
        if self.is_sneaking and not state.immersed:
            speed_multiplier *= SNEAK_SPEED_MULTIPLIER
        if state.dominant_fluid == WATER:
            speed_multiplier *= WATER_MOVE_MULTIPLIER
            current_speed = WATER_CURRENT_SPEED
        elif state.dominant_fluid == LAVA:
            speed_multiplier *= LAVA_MOVE_MULTIPLIER
            current_speed = LAVA_CURRENT_SPEED
        else:
            current_speed = 0.0
        horizontal_speed = self.speed * speed_multiplier

        current_x, current_y, current_z = state.current
        if state.immersed:
            # Both liquids cushion a fall, have drag/buoyancy and remain
            # non-solid. Water supports faster upward swimming than lava.
            self.fall_distance = 0.0
            self._fall_cushioned = True
            immersion = max(0.0, min(1.0, state.overlap))
            buoyancy_target = -0.30 + 1.35 * min(1.0, immersion / 0.55)
            if self.is_diving:
                buoyancy_target = -(
                    LAVA_DIVE_SPEED if state.dominant_fluid == LAVA else WATER_DIVE_SPEED
                )
            response = (
                LAVA_VERTICAL_RESPONSE
                if state.dominant_fluid == LAVA
                else WATER_VERTICAL_RESPONSE
            )
            blend = 1.0 - math.exp(-response * dt)
            self.vertical_velocity += (buoyancy_target - self.vertical_velocity) * blend
            if bool(mouse.locked) and bool(held_keys["space"]) and not self.is_diving:
                acceleration = (
                    LAVA_SWIM_ACCELERATION
                    if state.dominant_fluid == LAVA
                    else WATER_SWIM_ACCELERATION
                )
                max_rise = (
                    LAVA_MAX_RISE_SPEED
                    if state.dominant_fluid == LAVA
                    else WATER_MAX_RISE_SPEED
                )
                self.vertical_velocity = min(
                    max_rise,
                    self.vertical_velocity + acceleration * dt,
                )
            self.vertical_velocity = max(LIQUID_MAX_SINK_SPEED, self.vertical_velocity)
        elif ladder_contact:
            # Ladders cancel accumulated fall distance and limit downward
            # sliding. Space engages this ladder; W can then sustain climbing
            # until the body leaves its actual rung plane.
            self.fall_distance = 0.0
            self._fall_cushioned = True
            if shift_key:
                self.vertical_velocity = 0.0
            elif bool(mouse.locked) and bool(held_keys["space"]):
                self._ladder_climb_engaged = True
                self.vertical_velocity = LADDER_CLIMB_SPEED
            elif (self._ladder_climb_engaged and bool(mouse.locked)
                  and bool(held_keys["w"])):
                self.vertical_velocity = LADDER_CLIMB_SPEED
            else:
                self.vertical_velocity = max(
                    -LADDER_MAX_SLIDE_SPEED,
                    self.vertical_velocity - GRAVITY * dt,
                )
        elif self.is_levitating:
            self.fall_distance = 0.0
            self._fall_cushioned = True
            target = min(8.0, LEVITATION_RISE_SPEED * (self.levitation_amplifier + 1))
            self.vertical_velocity += (target - self.vertical_velocity) * (
                1.0 - math.exp(-LEVITATION_RESPONSE * dt)
            )
            if self.vertical_velocity > 0.0:
                self.grounded = False
        elif self.is_gliding:
            self._update_glide_velocity(dt)
        else:
            gravity_multiplier = COBWEB_GRAVITY_MULTIPLIER if self.in_cobweb else 1.0
            self.vertical_velocity -= GRAVITY * gravity_multiplier * dt

        if self.in_cobweb:
            self._limit_cobweb_velocity()

        displacement_x = (move_x * horizontal_speed + current_x * current_speed) * dt
        displacement_y = (self.vertical_velocity + current_y * current_speed) * dt
        displacement_z = (move_z * horizontal_speed + current_z * current_speed) * dt
        if self.is_gliding:
            displacement_x = self._glide_velocity[0] * dt
            displacement_z = self._glide_velocity[1] * dt

        largest = max(abs(displacement_x), abs(displacement_y), abs(displacement_z))
        substeps = max(1, math.ceil(largest / COLLISION_SUBSTEP))
        step_x = displacement_x / substeps
        step_y = displacement_y / substeps
        step_z = displacement_z / substeps

        movement_token = self._movement_lifecycle_token()
        protect_edge = bool(
            self.is_sneaking and not state.immersed
            and self.grounded and self.vertical_velocity <= 0.0
        )
        self.grounded = False
        step_performed = False
        for _ in range(substeps):
            stepped = self._move_axis(
                0, self._sneak_safe_step(0, step_x) if protect_edge else step_x,
                allow_water_exit=move_x * step_x > 1e-12,
                allow_ground_step=move_x * step_x > 1e-12,
                step_seconds=dt / substeps,
            )
            if stepped:
                step_performed = True
                step_y = 0.0
            if self._movement_lifecycle_token() != movement_token:
                return
            stepped = self._move_axis(
                2, self._sneak_safe_step(2, step_z) if protect_edge else step_z,
                allow_water_exit=move_z * step_z > 1e-12,
                allow_ground_step=move_z * step_z > 1e-12,
                step_seconds=dt / substeps,
            )
            if stepped:
                step_performed = True
                step_y = 0.0
            if self._movement_lifecycle_token() != movement_token:
                return
            self._move_axis(1, step_y, step_seconds=dt / substeps)
            if self._movement_lifecycle_token() != movement_token:
                return

        if step_performed:
            # The remaining horizontal substeps can cross a corner or leave
            # the tread/bank again. Publish contact and support at the final feet.
            state = self.sample_fluid_state()
            self.grounded = self._has_ground_support(float(self.x), float(self.z))

        # Horizontal movement can enter or leave the thin ladder plane during
        # this frame.  Publish the final contact state and clear any small dry
        # descent accumulated by _move_axis while the ladder was supporting the
        # player, so stepping off starts a fresh fall on the following frame.
        final_ladder_contact = bool(not state.immersed and self._touches_ladder())
        self._ladder_contact = final_ladder_contact
        if not final_ladder_contact:
            self._ladder_climb_engaged = False
        if final_ladder_contact or self.in_cobweb:
            self.fall_distance = 0.0
            self._fall_cushioned = True
        if self.grounded or final_ladder_contact or self.in_cobweb or self._touches_fluid():
            self.stop_gliding()

        # A tiny downward probe keeps grounded stable while standing still.
        if not self.grounded and self.vertical_velocity <= 0.0:
            self._probe_ground()
            if self._movement_lifecycle_token() != movement_token:
                return
        self._update_magma_damage(frame_dt)

    @staticmethod
    def _modifier_held(name: str) -> bool:
        return bool(held_keys[name] or held_keys[f"left {name}"] or held_keys[f"right {name}"])

    def _update_crouch(self, requested: bool) -> None:
        crouched = bool(requested)
        if not crouched and self.is_sneaking:
            minimum, maximum = self.aabb_at()
            maximum = (maximum[0], float(self.y) + self._standing_height, maximum[2])
            crouched = any(self._colliding_boxes(minimum, maximum))
        self.is_sneaking = crouched
        self.height = self._sneak_height if crouched else self._standing_height
        self.eye_height = self._sneak_eye_height if crouched else self._standing_eye_height
        camera.y = self.eye_height

    def _has_ground_support(
        self, x: float, z: float, *, feet_y: float | None = None
    ) -> bool:
        """Pure feet probe: no fall callbacks or whole-body wall collisions."""
        half = self.width * 0.5
        y = float(self.y) if feet_y is None else feet_y
        return any(self._colliding_boxes(
            (x-half, y-4.0*COLLISION_EPSILON, z-half),
            (x+half, y, z+half),
        ))

    def _sneak_safe_step(self, axis: int, amount: float) -> float:
        # Only locomotion calls this.  Knockback and airborne movement retain
        # their ordinary collision path and can still carry a player off ledges.
        if abs(amount) <= 1e-12 or not self._has_ground_support(float(self.x), float(self.z)):
            return amount
        def supported(fraction: float) -> bool:
            # Panda stores Entity coordinates in single precision.  Check that
            # stored position so rounding cannot move a safe step off a ledge.
            candidate = Vec3(
                float(self.x) + (amount * fraction if axis == 0 else 0.0),
                float(self.y),
                float(self.z) + (amount * fraction if axis == 2 else 0.0),
            )
            return self._has_ground_support(float(candidate.x), float(candidate.z))
        if supported(1.0):
            return amount
        low, high = 0.0, 1.0
        for _ in range(12):
            middle = (low + high) * 0.5
            if supported(middle):
                low = middle
            else:
                high = middle
        return amount * low

    def _zoom_input_available(self) -> bool:
        if not (self.movement_ready and self._mouse_look_ready
                and self._mouse_capture.requested and bool(mouse.locked)):
            return False
        if self._zoom_allowed is not None and not self._zoom_allowed():
            return False
        # Input events can arrive before this frame's capture update. Check
        # foreground state without sampling/consuming relative mouse motion.
        window = self._mouse_capture.window_provider()
        if window is not None and hasattr(window, "get_properties"):
            properties = window.get_properties()
            return bool(properties.get_foreground() and not properties.get_minimized())
        return True

    def _set_zooming(self, enabled: bool) -> None:
        value = bool(enabled)
        if value and not self.is_zooming:
            self._unzoomed_fov = float(camera.fov)
        elif not value and self.is_zooming:
            camera.fov = self._unzoomed_fov
        self.is_zooming = value
        if value:
            camera.fov = ZOOM_FOV

    def _update_zoom(self) -> None:
        # A key-down belongs to one uninterrupted gameplay capture. Clearing
        # this local latch leaves C available to the inventory, and prevents
        # a missed key-up during focus loss from zooming again after refocus.
        if not self._zoom_input_available() or not bool(held_keys["c"]):
            self._zoom_key_down = False
        self._set_zooming(self._zoom_key_down)

    def _update_sprint_fov(self, dt: float, sprinting: bool) -> float:
        """Ease normal movement FOV while held zoom stays at exactly 30."""

        target = self.base_fov + (self.sprint_fov_bonus if sprinting else 0.0)
        try:
            current = self._unzoomed_fov if self.is_zooming else float(camera.fov)
        except (AttributeError, TypeError, ValueError):
            current = self.base_fov
        elapsed = max(0.0, float(dt))
        if self.sprint_fov_response <= 0.0 or elapsed <= 0.0:
            value = target if self.sprint_fov_response <= 0.0 else current
        else:
            blend = 1.0 - math.exp(-self.sprint_fov_response * elapsed)
            value = current + (target - current) * blend
            if abs(value - target) < 1e-4:
                value = target
        self._unzoomed_fov = value
        camera.fov = ZOOM_FOV if self.is_zooming else value
        return float(camera.fov)

    def reset_camera_fov(self) -> None:
        """Restore the profile FOV, for menus or external camera transitions."""

        self.is_sprinting = False
        self.is_zooming = False
        self._zoom_key_down = False
        self._unzoomed_fov = self.base_fov
        camera.fov = self.base_fov

    @staticmethod
    def _finite_fraction(value: object) -> float | None:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(result):
            return None
        return max(0.0, min(1.0, result))

    @staticmethod
    def _vector_tuple(value: object) -> tuple[float, float, float]:
        try:
            if all(hasattr(value, axis) for axis in ("x", "y", "z")):
                result = (
                    float(getattr(value, "x")),
                    float(getattr(value, "y")),
                    float(getattr(value, "z")),
                )
            else:
                result = tuple(float(component) for component in value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return (0.0, 0.0, 0.0)
        if len(result) != 3 or not all(math.isfinite(component) for component in result):
            return (0.0, 0.0, 0.0)
        return result

    def _fluid_surface_y(
        self,
        x: int,
        y: int,
        z: int,
        fluid: int,
    ) -> float:
        query = getattr(self.world, "fluid_surface_y_at", None)
        if callable(query):
            try:
                surface = query(x, y, z, fluid)
            except TypeError:
                try:
                    surface = query(x, y, z, fluid=fluid)
                except TypeError:
                    surface = None
            try:
                value = float(surface)
            except (TypeError, ValueError):
                value = float(y) + 1.0
            if math.isfinite(value):
                return max(float(y), min(float(y) + 1.0, value))
        return float(y) + 1.0

    def _fluid_cell_overlap(
        self,
        minimum: tuple[float, float, float],
        maximum: tuple[float, float, float],
        x: int,
        y: int,
        z: int,
        fluid: int,
    ) -> float:
        if self.world.get_block(x, y, z) != fluid:
            return 0.0
        surface_y = self._fluid_surface_y(x, y, z, fluid)
        overlap_x = max(0.0, min(maximum[0], x + 1.0) - max(minimum[0], float(x)))
        overlap_y = max(0.0, min(maximum[1], surface_y) - max(minimum[1], float(y)))
        overlap_z = max(0.0, min(maximum[2], z + 1.0) - max(minimum[2], float(z)))
        return overlap_x * overlap_y * overlap_z

    def _fallback_fluid_overlap(self, fluid: int) -> float:
        minimum, maximum = self.aabb_at()
        volume = max(
            1e-9,
            (maximum[0] - minimum[0])
            * (maximum[1] - minimum[1])
            * (maximum[2] - minimum[2]),
        )
        x_range, y_range, z_range = self._overlapped_voxel_range(self.position)
        overlap = sum(
            self._fluid_cell_overlap(minimum, maximum, x, y, z, fluid)
            for x in x_range
            for y in y_range
            for z in z_range
        )
        return max(0.0, min(1.0, overlap / volume))

    def _world_fluid_overlap(self, fluid: int) -> float:
        query = getattr(self.world, "fluid_overlap_fraction", None)
        if callable(query):
            minimum, maximum = self.aabb_at()
            try:
                value = query(minimum, maximum, fluid)
            except TypeError:
                try:
                    value = query(minimum, maximum, fluid=fluid)
                except TypeError:
                    value = None
            fraction = self._finite_fraction(value)
            if fraction is not None:
                return fraction
        return self._fallback_fluid_overlap(fluid)

    def _world_fluid_current(
        self,
        fluid: int,
    ) -> tuple[float, float, float]:
        query = getattr(self.world, "fluid_current_at", None)
        if not callable(query):
            return (0.0, 0.0, 0.0)
        minimum, maximum = self.aabb_at()
        x_range, y_range, z_range = self._overlapped_voxel_range(self.position)
        weighted_x = weighted_y = weighted_z = total_weight = 0.0
        for x in x_range:
            for y in y_range:
                for z in z_range:
                    weight = self._fluid_cell_overlap(
                        minimum,
                        maximum,
                        x,
                        y,
                        z,
                        fluid,
                    )
                    if weight <= 0.0:
                        continue
                    try:
                        value = query(x, y, z, fluid)
                    except TypeError:
                        try:
                            value = query(x, y, z, fluid=fluid)
                        except TypeError:
                            value = (0.0, 0.0, 0.0)
                    current_x, current_y, current_z = self._vector_tuple(value)
                    weighted_x += current_x * weight
                    weighted_y += current_y * weight
                    weighted_z += current_z * weight
                    total_weight += weight
        if total_weight <= 1e-9:
            return (0.0, 0.0, 0.0)
        return (
            weighted_x / total_weight,
            weighted_y / total_weight,
            weighted_z / total_weight,
        )

    def sample_fluid_state(self) -> PlayerFluidState:
        """Query water/lava overlap and currents through optional world APIs."""

        water = self._world_fluid_overlap(WATER)
        lava = self._world_fluid_overlap(LAVA)
        dominant = WATER if water >= lava else LAVA
        overlap = water if dominant == WATER else lava
        current = self._world_fluid_current(dominant) if overlap > 1e-6 else (0.0, 0.0, 0.0)
        state = PlayerFluidState(water, lava, current)
        self.fluid_state = state
        return state

    def _notify_fire_state(self) -> None:
        if self._fire_state_handler is None:
            return
        try:
            self._fire_state_handler(self.is_burning, self.fire_seconds_remaining)
        except TypeError:
            # Compatibility for a simple boolean-only visual callback.
            self._fire_state_handler(self.is_burning)  # type: ignore[call-arg]

    def _deal_environment_damage(self, amount: int, source: str) -> None:
        if self._damage_handler is None or int(amount) <= 0:
            return
        try:
            self._damage_handler(int(amount), source=source)
        except TypeError:
            self._damage_handler(int(amount))

    def _update_fire_lifecycle(
        self,
        dt: float,
        state: PlayerFluidState,
        *,
        world_fire_contact: bool | None = None,
    ) -> None:
        elapsed = max(0.0, float(dt))
        respawn_revision = self._respawn_revision
        dimension = getattr(self.world, "dimension", None)
        if state.water_overlap > 1e-6:
            self.extinguish()
            self._lava_damage_elapsed = 0.0
            self._was_in_lava = False
            return

        touching_lava = state.lava_overlap > 1e-6
        if touching_lava:
            entering = not self._was_in_lava
            self.set_on_fire(LAVA_FIRE_SECONDS)
            if (self._respawn_revision != respawn_revision
                    or getattr(self.world, "dimension", None) != dimension):
                return
            if entering:
                # Contact hurts on entry, then continues at the regular cadence.
                self._lava_damage_elapsed = LAVA_DAMAGE_INTERVAL
            self._lava_damage_elapsed += elapsed
            while self._lava_damage_elapsed >= LAVA_DAMAGE_INTERVAL:
                self._lava_damage_elapsed -= LAVA_DAMAGE_INTERVAL
                self._deal_environment_damage(LAVA_CONTACT_DAMAGE, "Lava")
                if (self._respawn_revision != respawn_revision
                        or getattr(self.world, "dimension", None) != dimension):
                    return
        else:
            self._lava_damage_elapsed = 0.0
        self._was_in_lava = touching_lava

        touching_fire = (
            self._touches_fire() if world_fire_contact is None else bool(world_fire_contact)
        )
        if touching_fire and not touching_lava:
            ignited = self.set_on_fire(LAVA_FIRE_SECONDS)
            if (self._respawn_revision != respawn_revision
                    or getattr(self.world, "dimension", None) != dimension):
                return
            if ignited:
                # Reuse the post-contact cadence, including its armor-aware
                # damage callback. Entry hurts once; sustained contact extends
                # the same burn rather than starting another damage clock.
                self._fire_damage_elapsed = FIRE_DAMAGE_INTERVAL

        if not self.is_burning:
            return
        self._fire_seconds_remaining = max(0.0, self._fire_seconds_remaining - elapsed)
        self._fire_damage_elapsed += elapsed
        while (
            self._fire_damage_elapsed >= FIRE_DAMAGE_INTERVAL
            and self._fire_seconds_remaining > 0.0
        ):
            self._fire_damage_elapsed -= FIRE_DAMAGE_INTERVAL
            self._deal_environment_damage(FIRE_DAMAGE, "Fire")
            if (self._respawn_revision != respawn_revision
                    or getattr(self.world, "dimension", None) != dimension):
                return
        if not self.is_burning:
            self._fire_damage_elapsed = 0.0
            self._notify_fire_state()

    def _touches_fire(self) -> bool:
        """Test the actual body volume against nonsolid placed fire cells."""

        x_range, y_range, z_range = self._overlapped_voxel_range(self.position)
        return any(
            self.world.get_block(x, y, z) == FIRE
            for x in x_range for y in y_range for z in z_range
        )

    def _touches_cobweb(self, position: Sequence[float] | None = None) -> bool:
        """Crossed web strands occupy their cell; boundary-only contact is dry."""

        x_range, y_range, z_range = self._overlapped_voxel_range(
            self.position if position is None else position
        )
        return any(
            self.world.get_block(x, y, z) == COBWEB
            for x in x_range for y in y_range for z in z_range
        )

    def _limit_cobweb_velocity(self) -> None:
        # Store the reduced velocity too: leaving a web must not release a
        # hidden falling/jumping impulse accumulated while entangled.
        self.vertical_velocity = max(
            -COBWEB_MAX_FALL_SPEED,
            min(COBWEB_MAX_RISE_SPEED, self.vertical_velocity),
        )
        self.fall_distance = 0.0
        self._fall_cushioned = True

    @staticmethod
    def _ladder_plane_for_cell(
        x: int,
        z: int,
        yaw: int,
    ) -> tuple[int, float]:
        """Return ``(axis, coordinate)`` for the mesher's rotated ladder."""

        saved_yaw = int(yaw) & 3
        inset = 1.0 - LADDER_MODEL_PLANE
        if saved_yaw == 0:
            return 2, float(z) + inset
        if saved_yaw == 1:
            return 0, float(x) + inset
        if saved_yaw == 2:
            return 2, float(z) + LADDER_MODEL_PLANE
        return 0, float(x) + LADDER_MODEL_PLANE

    def _touches_ladder(self) -> bool:
        """Test the body against rendered ladder planes, including yaw."""

        minimum, maximum = self.aabb_at()
        x_range, y_range, z_range = self._overlapped_voxel_range(self.position)
        rotation_query = getattr(self.world, "get_rotation", None)
        for x in x_range:
            for y in y_range:
                for z in z_range:
                    if self.world.get_block(x, y, z) != VILLAGE_LADDER:
                        continue
                    yaw = 0
                    if callable(rotation_query):
                        try:
                            yaw = int(rotation_query(x, y, z)) & 3
                        except (TypeError, ValueError):
                            yaw = 0
                    axis, plane = self._ladder_plane_for_cell(x, z, yaw)
                    if not (
                        minimum[1] < float(y) + 1.0 - COLLISION_EPSILON
                        and maximum[1] > float(y) + COLLISION_EPSILON
                    ):
                        continue
                    if axis == 0:
                        crosses_plane = (
                            minimum[0] - LADDER_CONTACT_EPSILON
                            <= plane
                            <= maximum[0] + LADDER_CONTACT_EPSILON
                        )
                        spans_face = (
                            minimum[2] < float(z) + 1.0 - COLLISION_EPSILON
                            and maximum[2] > float(z) + COLLISION_EPSILON
                        )
                    else:
                        crosses_plane = (
                            minimum[2] - LADDER_CONTACT_EPSILON
                            <= plane
                            <= maximum[2] + LADDER_CONTACT_EPSILON
                        )
                        spans_face = (
                            minimum[0] < float(x) + 1.0 - COLLISION_EPSILON
                            and maximum[0] > float(x) + COLLISION_EPSILON
                        )
                    if crosses_plane and spans_face:
                        return True
        return False

    def _standing_on_block(self, block_id: int) -> bool:
        """Return whether a grounded foot-print is directly supported by ID."""

        if not self.grounded:
            return False
        minimum, maximum = self.aabb_at()
        support_y = math.floor(float(self.y) - 2.0 * COLLISION_EPSILON)
        if abs(float(self.y) - (float(support_y) + 1.0)) > (
            4.0 * COLLISION_EPSILON
        ):
            return False
        min_x = math.floor(minimum[0] + COLLISION_EPSILON)
        max_x = math.floor(maximum[0] - COLLISION_EPSILON)
        min_z = math.floor(minimum[2] + COLLISION_EPSILON)
        max_z = math.floor(maximum[2] - COLLISION_EPSILON)
        return any(
            self.world.get_block(x, support_y, z) == int(block_id)
            for x in range(min_x, max_x + 1)
            for z in range(min_z, max_z + 1)
        )

    def _update_magma_damage(self, dt: float) -> None:
        """Magma hurts supported, standing feet; sneaking resets its cadence."""

        elapsed = max(0.0, float(dt))
        on_magma = self._standing_on_block(MAGMA_BLOCK)
        if not on_magma or self.is_sneaking:
            self._magma_damage_elapsed = 0.0
            self._was_on_magma = False
            return
        if not self._was_on_magma:
            # Make the hazard responsive on the landing frame, then retain a
            # deterministic half-second cadence while the player remains on it.
            self._was_on_magma = True
            self._magma_damage_elapsed = 0.0
            self._deal_environment_damage(MAGMA_CONTACT_DAMAGE, "Magma block")
            # A lethal damage callback can synchronously reset the player.
            return
        self._was_on_magma = True
        self._magma_damage_elapsed += elapsed
        while self._magma_damage_elapsed + 1.0e-9 >= MAGMA_DAMAGE_INTERVAL:
            self._magma_damage_elapsed -= MAGMA_DAMAGE_INTERVAL
            self._deal_environment_damage(MAGMA_CONTACT_DAMAGE, "Magma block")
            # A lethal damage callback can synchronously reset the player.
            # Respect that reset instead of resurrecting the old contact state.
            if not self._was_on_magma:
                return

    def _update_mouse_look(self) -> None:
        self._mouse_look_ready = self._mouse_capture.ready(float(time.dt))
        if not self._mouse_look_ready:
            return
        velocity = mouse.velocity
        self.rotation_y += float(velocity[0]) * self.mouse_sensitivity
        self.pitch -= float(velocity[1]) * self.mouse_sensitivity
        self.pitch = max(-89.0, min(89.0, self.pitch))
        camera.rotation_x = self.pitch

    def set_mouse_locked(self, locked: bool) -> None:
        if not locked:
            self._mouse_look_ready = False
            self.reset_camera_fov()
        self._mouse_capture.set_locked(locked)

    def aabb_at(
        self, position: Sequence[float] | None = None
    ) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        if position is None:
            center_x, feet_y, center_z = float(self.x), float(self.y), float(self.z)
        else:
            center_x, feet_y, center_z = map(float, position)
        half_width = self.width * 0.5
        return (
            (center_x - half_width, feet_y, center_z - half_width),
            (center_x + half_width, feet_y + self.height, center_z + half_width),
        )

    def intersects_block(self, block_position: Sequence[int]) -> bool:
        minimum, maximum = self.aabb_at()
        return aabb_intersects_block(minimum, maximum, block_position)

    def _overlapped_voxel_range(
        self, position: Sequence[float], *, height: float | None = None
    ) -> tuple[range, range, range]:
        minimum, maximum = self.aabb_at(position)
        min_x = math.floor(minimum[0] + COLLISION_EPSILON)
        max_x = math.floor(maximum[0] - COLLISION_EPSILON)
        min_y = math.floor(minimum[1] + COLLISION_EPSILON)
        top = maximum[1] if height is None else float(position[1]) + height
        max_y = math.floor(top - COLLISION_EPSILON)
        min_z = math.floor(minimum[2] + COLLISION_EPSILON)
        max_z = math.floor(maximum[2] - COLLISION_EPSILON)
        return (
            range(min_x, max_x + 1),
            range(min_y, max_y + 1),
            range(min_z, max_z + 1),
        )

    def _try_liquid_exit(self, candidate: Sequence[float], landing_y: float) -> bool:
        """Lift from water or lava onto a low bank if both body paths are clear."""
        start = (float(self.x), float(self.y), float(self.z))
        rise = landing_y - start[1]
        if (not 0.0 < rise < LIQUID_EXIT_MAX_RISE or self.is_diving
                or (bool(mouse.locked) and self._modifier_held("shift"))
                or not self._touches_fluid()):
            return False

        # Verify Panda's stored coordinates, including rounding at distant
        # banks, before committing any part of the upward/horizontal move.
        target = Vec3(candidate[0], landing_y + COLLISION_EPSILON, candidate[2])
        lifted = (start[0], float(target.y), start[2])
        destination = (float(target.x), float(target.y), float(target.z))
        if not self._has_ground_support(
            destination[0], destination[2], feet_y=destination[1]
        ):
            return False

        if not self._clear_step_paths(start, lifted, destination):
            return False

        self.position = target
        self.vertical_velocity = 0.0
        self.fall_distance = 0.0
        self._fall_cushioned = True
        self.grounded = True
        return True

    def _colliding_boxes(self, minimum, maximum):
        """Yield only solid components intersecting this open body box.

        World solidity remains authoritative, including unloaded chunk walls
        and doors. Stairs and slabs alone refine that solidity to model bounds.
        """
        ranges = tuple(range(math.floor(minimum[axis] + COLLISION_EPSILON),
                             math.floor(maximum[axis] - COLLISION_EPSILON) + 1)
                       for axis in range(3))
        block_query = getattr(self.world, "get_block", None)
        rotation_query = getattr(self.world, "get_rotation", None)
        for y in ranges[1]:
            for z in ranges[2]:
                for x in ranges[0]:
                    if not self.world.is_solid(x, y, z):
                        continue
                    block_id = block_query(x, y, z) if callable(block_query) else -1
                    yaw = rotation_query(x, y, z) if callable(rotation_query) else 0
                    for bounds in player_collision_boxes(block_id, int(yaw or 0) & 3):
                        box = (x+bounds[0], y+bounds[1], z+bounds[2],
                               x+bounds[3], y+bounds[4], z+bounds[5])
                        if all(box[axis] < maximum[axis] - COLLISION_EPSILON
                               and box[axis+3] > minimum[axis] + COLLISION_EPSILON
                               for axis in range(3)):
                            yield box

    def _clear_step_paths(self, start, lifted, destination) -> bool:
        """Sweep the entire body vertically, then along the proposed move."""
        for path_start, path_end in ((start, lifted), (lifted, destination)):
            start_min, start_max = self.aabb_at(path_start)
            end_min, end_max = self.aabb_at(path_end)
            minimum = tuple(min(start_min[axis], end_min[axis]) for axis in range(3))
            maximum = tuple(max(start_max[axis], end_max[axis]) for axis in range(3))
            if any(self._colliding_boxes(minimum, maximum)):
                return False
        return True

    def _try_ground_step(self, candidate: Sequence[float], landing_y: float) -> bool:
        """Walk up a supported half-block tread when both body paths fit."""
        start = (float(self.x), float(self.y), float(self.z))
        rise = landing_y - start[1]
        if (not 0.0 < rise <= GROUND_STEP_MAX_RISE + COLLISION_EPSILON
                or self.vertical_velocity > 0.0 or self.is_gliding
                or self.is_levitating or self.in_cobweb or self._touches_ladder()
                or self._touches_fluid()
                or not self._has_ground_support(start[0], start[2])):
            return False
        target = Vec3(candidate[0], landing_y + COLLISION_EPSILON, candidate[2])
        lifted = (start[0], float(target.y), start[2])
        destination = (float(target.x), float(target.y), float(target.z))
        if (not self._has_ground_support(destination[0], destination[2],
                                         feet_y=destination[1])
                or not self._clear_step_paths(start, lifted, destination)):
            return False

        self.position = target
        self.vertical_velocity = 0.0
        self.fall_distance = 0.0
        self._fall_cushioned = True
        self.grounded = True
        return True

    def _try_water_exit(self, candidate: Sequence[float], landing_y: float) -> bool:
        """Compatibility entry point for the shared liquid bank movement."""
        return self._try_liquid_exit(candidate, landing_y)

    def _move_axis(
        self, axis: int, amount: float, *, allow_water_exit: bool = False,
        allow_ground_step: bool = False,
        step_seconds: float = MAX_FRAME_DT,
    ) -> bool:
        """Resolve solid shapes; optional lift flags are only for locomotion."""
        if abs(amount) <= 1e-12:
            return False

        previous_y = float(self.y)
        candidate = [float(self.x), previous_y, float(self.z)]
        candidate[axis] += amount
        if self.in_cobweb or self._touches_cobweb(candidate):
            # Check every collision substep, including its proposed endpoint,
            # so high-speed falls and knockback cannot skip over a web. This
            # changes actual travel, while solid collision remains unchanged.
            self.stop_gliding()
            self._limit_cobweb_velocity()
            if axis in (0, 2):
                amount *= COBWEB_MOVE_MULTIPLIER
            else:
                elapsed = max(0.0, float(step_seconds))
                amount = max(-COBWEB_MAX_FALL_SPEED * elapsed,
                             min(COBWEB_MAX_RISE_SPEED * elapsed, amount))
            candidate[axis] = float(self.position[axis]) + amount
        collided = False
        landing_y = -math.inf
        resolved = candidate[axis]
        half_width = self.width * 0.5

        for box in self._colliding_boxes(*self.aabb_at(candidate)):
            collided = True
            landing_y = max(landing_y, box[4])
            if amount > 0.0:
                extent = self.height if axis == 1 else half_width
                resolved = min(resolved, box[axis] - extent - COLLISION_EPSILON)
            else:
                extent = 0.0 if axis == 1 else half_width
                resolved = max(resolved, box[axis+3] + extent + COLLISION_EPSILON)

        if (collided and axis in (0, 2) and allow_water_exit
                and self._try_liquid_exit(candidate, landing_y)):
            return True
        if (collided and axis in (0, 2) and allow_ground_step
                and self._try_ground_step(candidate, landing_y)):
            return True

        if axis == 0:
            self.x = resolved
        elif axis == 1:
            self.y = resolved
            if amount < 0.0:
                moved_down = max(0.0, previous_y - float(self.y))
                if self._touches_fluid() or self.in_cobweb or self.is_levitating:
                    self.fall_distance = 0.0
                    self._fall_cushioned = True
                else:
                    # Once the player leaves water, only the new dry drop counts.
                    if self._fall_cushioned:
                        self._fall_cushioned = False
                    self.fall_distance += moved_down
            if collided:
                if amount < 0.0:
                    self.grounded = True
                    self._finish_fall()
                self.vertical_velocity = 0.0
        else:
            self.z = resolved
        if collided and axis in (0, 2) and self.is_gliding:
            impact = abs(self._glide_velocity[0 if axis == 0 else 1])
            self.stop_gliding()
            self._deal_environment_damage(
                int(math.ceil(max(0.0, impact - 8.0) * 0.6)), "elytra_collision",
            )
        return False

    def _probe_ground(self) -> None:
        if self._has_ground_support(float(self.x), float(self.z)):
            self.grounded = True
            self._finish_fall()

    def _touches_fluid(self, fluid: int | None = None) -> bool:
        if fluid in (WATER, LAVA):
            return self._world_fluid_overlap(int(fluid)) > 1e-6
        return (
            self._world_fluid_overlap(WATER) > 1e-6
            or self._world_fluid_overlap(LAVA) > 1e-6
        )

    def _touches_water(self) -> bool:
        """Compatibility helper retained for existing fall-damage callers."""

        return self._touches_fluid(WATER)

    def _finish_fall(self) -> None:
        distance = max(0.0, float(self.fall_distance))
        gliding = self.is_gliding
        impact_speed = max(0.0, -float(self.vertical_velocity))
        cushioned = bool(
            self._fall_cushioned or self._touches_fluid()
            or self.in_cobweb or self.is_levitating
        )
        self.stop_gliding()
        self.fall_distance = 0.0
        self._fall_cushioned = False
        if cushioned:
            return
        if gliding:
            # A controlled glide can cover a tall drop safely; a steep dive
            # still hurts according to its actual landing speed.
            self._deal_environment_damage(
                int(math.ceil(max(0.0, impact_speed - 7.0) / 2.0)), "Fall damage",
            )
            return
        # Vanilla grants three blocks, then rounds any positive excess up to a
        # full damage point (for example 3.01 blocks already costs one HP).
        damage = int(math.ceil(max(0.0, distance - 3.0) - 1e-9))
        if damage <= 0:
            return
        if self._damage_handler is None:
            return
        try:
            self._damage_handler(damage, source="Fall damage")
        except TypeError:
            self._damage_handler(damage)
