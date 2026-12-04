"""Camera-space explorer hand and held-item presentation.

The viewmodel is deliberately independent from inventory bookkeeping.  The
interaction layer supplies the authoritative held item key and action events;
this module only owns the scene hierarchy and deterministic animation poses.
Keeping the grip below the logical hand root guarantees that the hand and item
always animate together without inheriting the hand mesh's non-uniform scale.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Callable, Mapping

from ursina import Entity, Mesh, Texture, Vec3, camera, color, mouse, time

from gear_meshes import explorer_arm_mesh


VIEWMODEL_REST_POSITION = (0.53, -0.43, 0.82)
VIEWMODEL_REST_ROTATION = (12.0, -18.0, -12.0)
VIEWMODEL_ATTACK_SECONDS = 0.28
VIEWMODEL_MINE_SECONDS = 0.36
VIEWMODEL_USE_SECONDS = 0.24


@dataclass(frozen=True, slots=True)
class ViewModelPose:
    """One local transform for the shared hand-and-item motion root."""

    position: tuple[float, float, float]
    rotation: tuple[float, float, float]


def make_minecraft_hand_mesh() -> Mesh:
    """Build this edition's jacket cuff and gloved hand."""
    return explorer_arm_mesh()


def make_minecraft_arm_armor_mesh() -> Mesh:
    return explorer_arm_mesh(armored=True)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def viewmodel_pose(action: str, phase: float) -> ViewModelPose:
    """Return a deterministic pose for an action phase in ``0..1``.

    The endpoints of every action are exactly the rest pose.  This makes input
    cancellation and item swaps safe and also keeps the animation directly
    testable without Ursina's asynchronous animator helpers.
    """

    progress = _clamp01(phase)
    x, y, z = VIEWMODEL_REST_POSITION
    rx, ry, rz = VIEWMODEL_REST_ROTATION
    if progress <= 0.0 or progress >= 1.0:
        return ViewModelPose(VIEWMODEL_REST_POSITION, VIEWMODEL_REST_ROTATION)
    arc = math.sin(math.pi * progress)
    name = str(action).strip().lower()

    if name == "attack":
        x -= 0.30 * arc
        y -= 0.24 * arc
        z -= 0.10 * arc
        rx += 50.0 * arc
        ry -= 30.0 * arc
        rz -= 68.0 * arc
    elif name == "mine":
        side = math.sin(math.tau * progress)
        x -= 0.15 * arc
        y -= 0.29 * arc
        z -= 0.07 * arc
        rx += 66.0 * arc
        ry += 12.0 * side
        rz -= 46.0 * arc
    elif name == "use":
        x += 0.05 * arc
        y -= 0.13 * arc
        z += 0.09 * arc
        rx -= 30.0 * arc
        ry += 9.0 * arc
        rz += 12.0 * arc

    return ViewModelPose((x, y, z), (rx, ry, rz))


class FirstPersonViewModel(Entity):
    """A camera child containing ``hand -> grip -> held_item``.

    Missing optional textures never disable the feature.  A small coloured
    primitive remains visible in open-asset builds and in the runtime stub,
    while configured item textures are loaded with nearest filtering.
    """

    def __init__(
        self,
        *,
        parent: Entity | None = None,
        item_texture_paths: Mapping[str, object] | None = None,
        hand_texture: object | None = None,
        equipment_provider: Callable[[], Mapping[str, object | None]] | None = None,
    ) -> None:
        super().__init__(
            parent=camera if parent is None else parent,
            name="first_person_viewmodel",
            model=None,
            collider=None,
        )
        if item_texture_paths is None or hand_texture is None:
            try:
                import settings as game_settings

                if item_texture_paths is None:
                    item_texture_paths = getattr(
                        game_settings,
                        "ITEM_TEXTURE_PATHS",
                        {},
                    )
                if hand_texture is None:
                    hand_texture = getattr(
                        game_settings,
                        "PLAYER_HAND_TEXTURE_PATH",
                        None,
                    )
            except Exception:
                if item_texture_paths is None:
                    item_texture_paths = {}
        self.item_texture_paths = dict(item_texture_paths or {})
        self._texture_cache: dict[str, object] = {}
        self.item_key: str | None = None
        self._requested_visible = True
        self._action = "idle"
        self._action_elapsed = 0.0
        self._mining_active = False
        self._bow_charge: float | None = None
        self._bow_texture_key: str | None = None
        self._equipment_provider = equipment_provider
        self._arm_armor_item: str | None = None

        # ``hand`` is an unscaled logical animation root.  The visible arm and
        # its grip are siblings below it, avoiding scale distortion of the item.
        self.hand = Entity(
            parent=self,
            name="minecraft_first_person_hand",
            model=None,
            collider=None,
            position=VIEWMODEL_REST_POSITION,
            rotation=VIEWMODEL_REST_ROTATION,
        )
        resolved_hand_texture = self._load_texture(hand_texture)
        self.hand_mesh = Entity(
            parent=self.hand,
            name="minecraft_first_person_hand_mesh",
            model=make_minecraft_hand_mesh(),
            texture=resolved_hand_texture,
            collider=None,
            position=(0.0, -0.02, 0.0),
            rotation=(8.0, 0.0, 0.0),
            scale=0.16,
            color=(
                color.rgba32(255, 255, 255, 255)
                if resolved_hand_texture is not None
                else color.rgba32(198, 139, 103, 255)
            ),
            unlit=True,
            always_on_top=True,
        )
        self.grip = Entity(
            parent=self.hand,
            name="minecraft_first_person_grip",
            model=None,
            collider=None,
            position=(-0.01, 0.11, -0.015),
            rotation=(0.0, 0.0, 0.0),
        )
        self.held_item = Entity(
            parent=self.grip,
            name="minecraft_held_item",
            model="quad",
            texture=None,
            collider=None,
            position=(0.0, 0.18, -0.015),
            rotation=(0.0, -18.0, -38.0),
            scale=(0.43, 0.43, 0.43),
            color=color.rgba32(226, 226, 226, 255),
            double_sided=True,
            unlit=True,
            always_on_top=True,
            enabled=False,
        )
        for node in (self.hand_mesh, self.held_item):
            try:
                node.set_transparency(True)
            except Exception:
                pass
            # Runtime-stub Entities accept ordinary attributes, while real
            # Ursina routes these through its render-state setters.
            try:
                node.always_on_top = True
                node.unlit = True
            except Exception:
                pass
        from item_visuals import configure_item_shader
        configure_item_shader(self.hand_mesh, resolved_hand_texture)
        configure_item_shader(self.held_item, None)
        self.arm_armor_layers: list[Entity] = []
        for index in range(2):
            armor = Entity(
                parent=self.hand,
                name=f"minecraft_first_person_arm_armor_{index}",
                model=make_minecraft_arm_armor_mesh(),
                texture=None, collider=None,
                position=self.hand_mesh.position,
                rotation=self.hand_mesh.rotation,
                scale=self.hand_mesh.scale * (1 + index * .001),
                color=color.white, unlit=True, always_on_top=True, enabled=False,
            )
            armor.equipment_item = None
            armor.armor_texture_key = None
            armor.set_transparency(True)
            configure_item_shader(armor, None)
            # Both layers draw over the bare hand; item rendering stays last.
            set_bin = getattr(armor, "set_bin", None)
            if callable(set_bin):
                set_bin("fixed", index + 1)
            self.arm_armor_layers.append(armor)
        set_bin = getattr(self.held_item, "set_bin", None)
        if callable(set_bin):
            set_bin("fixed", 3)
        self.sync_equipment()

    def set_equipment_provider(
        self, provider: Callable[[], Mapping[str, object | None]] | None
    ) -> None:
        """Bind authoritative worn gear, including later inventory replacement."""

        self._equipment_provider = provider
        self.sync_equipment({} if provider is None else provider())

    def sync_equipment(self, equipment: Mapping[str, object | None] | None = None) -> None:
        """Only a worn chestplate contributes a sleeve to the visible right arm."""

        from player_armor_visuals import armor_item_for_slot, armor_texture_layers
        from settings import ARMOR_LAYER_PATHS
        from item_visuals import configure_item_shader

        if equipment is None:
            if self._equipment_provider is None:
                return
            equipment = self._equipment_provider()
        item = armor_item_for_slot(equipment.get("chest"), "chest")
        if item == self._arm_armor_item:
            return
        self._arm_armor_item = item
        layers = armor_texture_layers(item)
        for index, armor in enumerate(self.arm_armor_layers):
            armor.equipment_item = item
            if index >= len(layers):
                armor.armor_texture_key = None
                armor.texture = None
                armor.enabled = False
                continue
            key, tint = layers[index]
            texture = self._load_texture(ARMOR_LAYER_PATHS[key])
            armor.armor_texture_key = key
            armor.texture = texture
            armor.color = color.rgba32(*tint)
            configure_item_shader(armor, texture)
            armor.enabled = texture is not None

    @property
    def animation_active(self) -> bool:
        return self._mining_active or self._action != "idle" or self._bow_charge is not None

    @property
    def action(self) -> str:
        return self._action

    def _load_texture(self, source: object | None) -> object | None:
        if source is None:
            return None
        if isinstance(source, Texture):
            return source
        try:
            path = Path(source)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return source
        if not path.is_file():
            return None
        cache_key = str(path.resolve())
        cached = self._texture_cache.get(cache_key)
        if cached is None:
            try:
                cached = Texture(str(path), filtering="nearest")
            except Exception:
                return None
            self._texture_cache[cache_key] = cached
        return cached

    def _block_item_texture_source(self, item_key: str) -> object | None:
        """Resolve ``block:<id>`` inventory keys to their real local art."""

        if not item_key.startswith("block:"):
            return None
        try:
            block_id = int(item_key.split(":", 1)[1])
            from block_types import (
                BLOCK_TYPES,
                DOOR_BLOCK_IDS,
                OAK_DOOR,
                TILE_NAMES,
                TNT,
                base_item_block_id,
            )

            base_id = base_item_block_id(block_id)
            resolved_id = block_id if base_id is None else int(base_id)
            if resolved_id == TNT:
                special = self.item_texture_paths.get("tnt")
                if special is not None:
                    return special
            if resolved_id == OAK_DOOR or block_id in DOOR_BLOCK_IDS:
                special = self.item_texture_paths.get("oak_door")
                if special is not None:
                    return special
            tile_index = int(BLOCK_TYPES[resolved_id].tiles[3])
            tile_name = TILE_NAMES[tile_index]
        except (IndexError, KeyError, TypeError, ValueError):
            return None
        path = Path(__file__).resolve().parent / "assets" / "textures" / "tiles" / f"{tile_name}.png"
        return path if path.is_file() else None

    @staticmethod
    def _fallback_colour(item_key: str) -> object:
        key = item_key.lower()
        if "diamond" in key:
            return color.rgba32(85, 220, 205, 255)
        if "gold" in key:
            return color.rgba32(245, 205, 55, 255)
        if "iron" in key or "stone" in key:
            return color.rgba32(190, 194, 196, 255)
        if "wood" in key:
            return color.rgba32(145, 96, 52, 255)
        return color.rgba32(226, 226, 226, 255)

    def set_item(
        self,
        item_key: str | None,
        *,
        texture: object | None = None,
        model: object | None = None,
    ) -> None:
        """Display the authoritative selected item, or only the empty hand."""

        key = str(item_key) if item_key else None
        changed = key != self.item_key
        self.item_key = key
        if changed:
            self.reset_pose()
        if key is None:
            self.held_item.enabled = False
            self.held_item.texture = None
            return

        from loot import block_id_from_item
        from block_types import BLOCK_TYPES
        from item_visuals import BLOCK_ITEM_SPRITE_KEYS

        block_id = block_id_from_item(key)
        cube_item = block_id is not None and block_id not in BLOCK_ITEM_SPRITE_KEYS
        sprite_key = BLOCK_ITEM_SPRITE_KEYS.get(block_id, key)
        source = texture if texture is not None else self.item_texture_paths.get(sprite_key)
        if cube_item and model is None:
            from item_visuals import make_block_item_mesh
            from settings import ATLAS_PATH

            model = make_block_item_mesh(block_id)
            source = ATLAS_PATH
        if source is None:
            source = self._block_item_texture_source(key)
        resolved_texture = self._load_texture(source)
        from item_visuals import assign_item_model
        assign_item_model(self.held_item, model if model is not None else "quad")
        self.held_item.texture = resolved_texture
        from item_visuals import configure_item_shader
        configure_item_shader(self.held_item, resolved_texture)
        if cube_item:
            # Counter the hand's resting roll. Blocks remain upright and show
            # their actual side/top faces with only a small perspective yaw.
            self.held_item.position = (-0.02, 0.20, 0.01)
            self.held_item.rotation = (-10.0, 38.0, 12.0)
            size = 0.25 if BLOCK_TYPES[block_id].shape == "skull" else 0.32
            self.held_item.scale = (size, size, size)
        else:
            self.held_item.position = (0.0, 0.18, -0.015)
            self.held_item.rotation = (0.0, -18.0, -38.0)
            self.held_item.scale = (0.43, 0.43, 0.43)
        self.held_item.color = (
            color.rgba32(255, 255, 255, 255)
            if resolved_texture is not None
            else self._fallback_colour(key)
        )
        self.held_item.enabled = True
        if key == "bow" and self._bow_charge is not None:
            self._bow_texture_key = None
            self.set_bow_charge(self._bow_charge)

    # A descriptive alias keeps integration call sites readable.
    set_held_item = set_item

    def begin_attack(self) -> None:
        self.set_bow_charge(None)
        self._mining_active = False
        self._begin_action("attack")

    def begin_use(self) -> None:
        self.set_bow_charge(None)
        self._mining_active = False
        self._begin_action("use")

    def begin_mine(self) -> None:
        self.set_mining_active(True)

    def end_mine(self) -> None:
        self.set_mining_active(False)

    def set_mining_active(self, active: bool) -> None:
        value = bool(active)
        if value and not self._mining_active:
            self._action_elapsed = 0.0
        self._mining_active = value
        if value:
            self._action = "mine"
        elif self._action == "mine":
            self.reset_pose()

    def _begin_action(self, action: str) -> None:
        self._action = action
        self._action_elapsed = 0.0

    def set_bow_charge(self, charge: float | None) -> None:
        """Select one of three draw sprites from the current charge fraction."""
        self._bow_charge = None if charge is None or self.item_key != "bow" else _clamp01(charge)
        if self.item_key != "bow":
            self._bow_texture_key = None
            return
        value = self._bow_charge
        stage = 2 if value is not None and value >= .9 else 1 if value is not None and value >= .65 else 0
        key = "bow" if value is None else f"bow_pulling_{stage}"
        if key != self._bow_texture_key:
            source = self.item_texture_paths.get(key) or self.item_texture_paths.get("bow")
            resolved = self._load_texture(source)
            self.held_item.texture = resolved
            from item_visuals import configure_item_shader
            configure_item_shader(self.held_item, resolved)
            self._bow_texture_key = key
        if value is not None:
            self._mining_active = False
            self._action = "draw"
            self._action_elapsed = 0.0
            x, y, z = VIEWMODEL_REST_POSITION
            rx, ry, rz = VIEWMODEL_REST_ROTATION
            self._apply_pose(ViewModelPose(
                (x - .18 - .08 * value, y + .10, z - .08 * value),
                (rx - 8.0, ry + 10.0, rz + 20.0),
            ))
        elif self._action == "draw":
            self._action = "idle"
            self._action_elapsed = 0.0
            self._apply_pose(viewmodel_pose("idle", 0.0))

    def reset_pose(self) -> None:
        self.set_bow_charge(None)
        self._mining_active = False
        self._action = "idle"
        self._action_elapsed = 0.0
        self._apply_pose(viewmodel_pose("idle", 0.0))

    def set_visible(self, visible: bool) -> None:
        self._requested_visible = bool(visible)
        self.hand.enabled = self._requested_visible and bool(
            getattr(mouse, "locked", True)
        )
        if not self.hand.enabled:
            self.reset_pose()

    def _apply_pose(self, pose: ViewModelPose) -> None:
        self.hand.position = Vec3(*pose.position)
        self.hand.rotation = Vec3(*pose.rotation)

    def update(self, dt: float | None = None) -> None:
        """Advance the current action without relying on Ursina animators."""

        self.sync_equipment()
        # Keep this controller Entity enabled so Ursina continues calling
        # update while a menu has unlocked the mouse.  Only the presentation
        # root is hidden; otherwise it could never observe the relock itself.
        self.hand.enabled = self._requested_visible and bool(
            getattr(mouse, "locked", True)
        )
        if not self.hand.enabled:
            if self.animation_active:
                self.reset_pose()
            return
        elapsed = float(time.dt if dt is None else dt)
        elapsed = max(0.0, min(elapsed, 0.25))
        if elapsed <= 0.0:
            return

        if self._bow_charge is not None:
            self.set_bow_charge(self._bow_charge)
            return

        if self._mining_active:
            self._action = "mine"
            self._action_elapsed = (self._action_elapsed + elapsed) % VIEWMODEL_MINE_SECONDS
            self._apply_pose(
                viewmodel_pose("mine", self._action_elapsed / VIEWMODEL_MINE_SECONDS)
            )
            return

        durations = {
            "attack": VIEWMODEL_ATTACK_SECONDS,
            "use": VIEWMODEL_USE_SECONDS,
        }
        duration = durations.get(self._action)
        if duration is None:
            self._apply_pose(viewmodel_pose("idle", 0.0))
            return
        self._action_elapsed += elapsed
        phase = min(1.0, self._action_elapsed / duration)
        self._apply_pose(viewmodel_pose(self._action, phase))
        if phase >= 1.0:
            self.reset_pose()


__all__ = [
    "FirstPersonViewModel",
    "ViewModelPose",
    "VIEWMODEL_ATTACK_SECONDS",
    "VIEWMODEL_MINE_SECONDS",
    "VIEWMODEL_REST_POSITION",
    "VIEWMODEL_REST_ROTATION",
    "VIEWMODEL_USE_SECONDS",
    "make_minecraft_hand_mesh",
    "viewmodel_pose",
]
