"""Survival mining, drops, crafting, buckets, portals, and block interaction."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
import math
from pathlib import Path
import random
from types import SimpleNamespace
from typing import TYPE_CHECKING, Callable, Literal, Mapping, Sequence

from ursina import Entity, Texture, Vec3, application, camera, color, destroy, held_keys, mouse, time

import block_types as block_catalog
from block_types import (
    AIR, BLOCK_TYPES, BUILDABLE_BLOCK_IDS, CHEST, CRAFTING_TABLE, FURNACE, LAVA,
    MISSING_BLOCK, NETHER_PORTAL, OBSIDIAN, TILE_NAMES, WATER, is_solid_block,
)
from chunk import world_to_chunk
from chorus_teleport import CHORUS_FRUIT_COOLDOWN, find_chorus_destination
from loot import (
    CRAFTING_RECIPES,
    ITEM_DEFINITIONS,
    ItemStack,
    PlayerInventory,
    block_id_from_item,
    block_drop_item,
    block_drop_stack,
    block_item_key,
    generated_chest_loot,
    item_display_name,
    item_stack_from_record,
    item_stack_record,
    mining_time_seconds,
    placement_item_key,
)
from settings import (
    ACTION_COOLDOWN, ATLAS_PATH, BLOCK_REACH, CHUNK_HEIGHT, ITEM_TEXTURE_PATHS,
    LEGACY_TERRAIN_HEIGHT, TARGET_RAYCAST_INTERVAL,
    WORLD_SEED,
)
from savegame import (
    RespawnPoint,
    SaveFormatError,
    load_survival_state,
    save_survival_state,
)
from stations import StationStore
from player_session import PlayerSession, capture_player_session
from voxel_raycast import RaycastHit, voxel_dda
from world_objects import (
    BedInteractionAction,
    DoorAnimationState,
    find_door_pair,
    horizontal_facing_vector,
    resolve_bed_interaction,
    toggle_door,
    validate_bed_placement,
)

try:
    from villagers import (
        TradeCode,
        TradeLedger,
        assign_villager_profile,
        execute_trade,
        offers_for_profession,
    )
except ImportError:  # Portable builds may omit the optional social layer.
    TradeCode = TradeLedger = None  # type: ignore[assignment,misc]
    assign_villager_profile = offers_for_profession = None  # type: ignore[assignment]
    execute_trade = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from explosives import ExplosionController
    from first_person_viewmodel import FirstPersonViewModel
    from mobs import MobHit, MobManager
    from player_projectiles import PlayerArrowProjectile
    from player_controller import VoxelPlayer
    from ui import GameUI
    from world import VoxelWorld


PROJECT_ROOT = Path(__file__).resolve().parent
DIRECTLY_UNMINEABLE = frozenset((WATER, LAVA, NETHER_PORTAL))


def _crack_texture_paths() -> tuple[Path, ...]:
    """Use the original breaking overlays supplied with this build."""
    folder = PROJECT_ROOT / "assets" / "textures" / "breaking"
    paths = tuple(folder / f"destroy_stage_{stage}.png" for stage in range(10))
    return paths if all(path.is_file() for path in paths) else ()


@dataclass(slots=True)
class DroppedItem:
    item: str
    entity: Entity
    dimension: str
    base_y: float
    count: int = 1
    damage: int = 0
    age: float = 0.0
    vertical_velocity: float = 0.0
    horizontal_velocity: tuple[float, float] = (0.0, 0.0)
    contents: tuple[ItemStack | None, ...] | None = None


@dataclass(slots=True)
class SearchingEnderEye:
    entity: Entity
    dimension: str
    dimension_revision: int
    start: tuple[float, float, float]
    target: tuple[float, float, float]
    recoverable: bool
    age: float = 0.0


@dataclass(slots=True)
class EnderPearlProjectile:
    """One transient, dimension-owned thrown Ender Pearl."""

    entity: Entity
    dimension: str
    velocity: tuple[float, float, float]
    last_clear_position: tuple[float, float, float]
    age: float = 0.0
    dimension_revision: int = 0
    # Only a ladder-assisted launch against the upper Nether bedrock can
    # reproduce the roof clip. Ordinary projectiles carry no such provenance.
    nether_roof_target: tuple[int, int, int] | None = None


@dataclass(frozen=True, slots=True)
class PortalRectangle:
    axis: Literal["x", "z"]
    fixed: int
    inner_start: int
    bottom_y: int
    inner_width: int
    inner_height: int

    @property
    def outer_size(self) -> tuple[int, int]:
        return self.inner_width + 2, self.inner_height + 2

    def inside_cells(self) -> tuple[tuple[int, int, int], ...]:
        cells: list[tuple[int, int, int]] = []
        for horizontal in range(self.inner_start, self.inner_start + self.inner_width):
            for y in range(self.bottom_y, self.bottom_y + self.inner_height):
                cells.append(
                    (horizontal, y, self.fixed)
                    if self.axis == "x"
                    else (self.fixed, y, horizontal)
                )
        return tuple(cells)


def find_portal_rectangle(
    get_block: Callable[[int, int, int], int],
    seed: tuple[int, int, int],
    axis: Literal["x", "z"],
) -> PortalRectangle | None:
    """Find a valid 2×3..21×21 portal interior around one passable seed cell."""

    sx, sy, sz = map(int, seed)
    fixed = sz if axis == "x" else sx
    horizontal = sx if axis == "x" else sz

    def cell(h: int, y: int) -> tuple[int, int, int]:
        return (h, y, fixed) if axis == "x" else (fixed, y, h)

    def block(h: int, y: int) -> int:
        return int(get_block(*cell(h, y)))

    passable = (AIR, NETHER_PORTAL, block_catalog.FIRE)
    if block(horizontal, sy) not in passable:
        return None

    bottom = sy
    while bottom > sy - 20 and block(horizontal, bottom - 1) in passable:
        bottom -= 1
    if block(horizontal, bottom - 1) != OBSIDIAN:
        return None

    inner_left = horizontal
    while inner_left > horizontal - 20 and block(inner_left - 1, bottom) in passable:
        inner_left -= 1
    inner_right = horizontal
    while inner_right < horizontal + 20 and block(inner_right + 1, bottom) in passable:
        inner_right += 1
    width = inner_right - inner_left + 1
    if not 2 <= width <= 21:
        return None
    if block(inner_left - 1, bottom) != OBSIDIAN or block(inner_right + 1, bottom) != OBSIDIAN:
        return None
    if not all(block(h, bottom - 1) == OBSIDIAN for h in range(inner_left, inner_right + 1)):
        return None

    for height in range(1, 22):
        y = bottom + height - 1
        if block(inner_left - 1, y) != OBSIDIAN or block(inner_right + 1, y) != OBSIDIAN:
            return None
        if not all(block(h, y) in passable for h in range(inner_left, inner_right + 1)):
            return None
        top_y = bottom + height
        if all(block(h, top_y) == OBSIDIAN for h in range(inner_left, inner_right + 1)):
            if height < 3:
                return None
            return PortalRectangle(axis, fixed, inner_left, bottom, width, height)
    return None


class VoxelInteraction(Entity):
    """Interaction controller without terrain or mob colliders."""

    HOTBAR_SLOTS = 9

    def __init__(
        self,
        world: VoxelWorld,
        player: VoxelPlayer,
        ui: GameUI,
        mobs: MobManager | None = None,
        inventory: PlayerInventory | None = None,
        survival_path: Path | None = None,
        *,
        viewmodel: FirstPersonViewModel | None = None,
        audio: object | None = None,
        explosives: ExplosionController | None = None,
        atmosphere: object | None = None,
        door_visuals: object | None = None,
    ) -> None:
        super().__init__(name="voxel_interaction", model=None, collider=None)
        self.world = world
        self.player = player
        self.ui = ui
        self.mobs = mobs
        self.viewmodel = viewmodel
        self.audio = audio
        self.explosives = explosives
        self.atmosphere = atmosphere
        self.door_visuals = door_visuals
        self.selected_index = 0
        self.current_hit: RaycastHit | None = None
        self.current_liquid_hit: RaycastHit | None = None
        self.current_anchor_hit: RaycastHit | None = None
        self.current_fire_hit: RaycastHit | None = None
        self.current_mob_hit: MobHit | None = None
        self.current_boat_hit = None
        self._raycast_elapsed = TARGET_RAYCAST_INTERVAL
        self._cooldown_remaining = 0.0
        self._force_raycast = True

        self.inventory = inventory if inventory is not None else PlayerInventory()
        self._looted_chests: set[tuple[str, int, int, int]] = set()
        self._stations = StationStore()
        self.respawn_point: RespawnPoint | None = None
        self._villager_state: dict[str, object] = {"version": 1, "trades": {}}
        self._saved_enderman_state: dict[str, object] | None = None
        self._saved_boat_state: dict[str, object] | None = None
        self._pending_player_session: PlayerSession | None = None
        self._pending_stronghold_shortcut: tuple[object, int, int] | None = None
        self._trade_ledgers: dict[str, object] = {}
        self._villager_profiles: dict[tuple[str, int, int, int], object] = {}
        self._active_trade: tuple[object, object] | None = None
        self._active_trade_source: object | None = None
        self._active_trade_context: tuple[int, str, int, str] | None = None
        self._trade_committing = False
        self._trade_price_token: tuple[str, int] | None = None
        self._trade_displayed_offers: tuple[object, ...] = ()
        self._door_states: dict[tuple[str, int, int, int], DoorAnimationState] = {}
        self.survival_path = (
            Path(survival_path)
            if survival_path is not None
            else self._default_survival_path(world)
        )
        self._load_survival_state()
        from boats import BoatController
        self.boats = BoatController(world, player, state=self._saved_boat_state,
                                    status=self.ui.show_status)
        villager_state_setter = getattr(self.mobs, "set_villager_trade_state", None)
        if callable(villager_state_setter):
            villager_state_setter(self._villager_state)
        self._restore_enderman_state()
        self.selected_index = int(getattr(self.inventory, "selected_hotbar_slot", 0))
        self._autosave_elapsed = 0.0
        self._last_saved_signature: object | None = None
        self._inventory_open = False
        self._crafting_table_mode = False
        self._furnace_mode = False
        self._chest_mode = False
        self._chest_block_id = CHEST
        self._chest_station: tuple[str, int, int, int] | None = None
        self._crafting_table_station: tuple[str, int, int, int] | None = None
        self._furnace_station: tuple[str, int, int, int] | None = None
        self._recipe_index = 0
        self._mine_button_held = False
        self._boat_attack_button_held = False
        self._mining_key: tuple[str, int, int, int, int] | None = None
        self._mining_elapsed = 0.0
        self._mining_duration = 0.0
        self._mining_tool: str | None = None
        self._mining_slot: int | None = None
        self._mining_stack: ItemStack | None = None
        self._mining_stage = -1
        self._drops: list[DroppedItem] = []
        self._ender_pearls: list[EnderPearlProjectile] = []
        self._ender_eyes: list[SearchingEnderEye] = []
        self._removed_portable_stations: set[tuple[str, int, int, int]] = set()
        self._destroyed_crystal_notifications: set[tuple[str, int, int, int]] = set()
        self._item_frame_visuals = None
        self._player_arrows: list[PlayerArrowProjectile] = []
        self._player_projectile_epoch = 0
        self._bow_draw_stack: ItemStack | None = None
        self._bow_draw_slot: int | None = None
        self._bow_draw_world: tuple[str, int] | None = None
        self._bow_draw_elapsed = 0.0
        self._ender_pearl_cooldown = 0.0
        self._chorus_fruit_cooldown = 0.0
        self._chorus_rng = random.Random()
        projectile_cleanup_setter = getattr(
            self.ui,
            "set_player_projectile_cleanup",
            None,
        )
        if callable(projectile_cleanup_setter):
            projectile_cleanup_setter(self.clear_ender_pearls)
        self._drop_rng = random.Random(WORLD_SEED ^ 0xD20F5A11)
        self._drop_texture_cache: dict[int, Texture] = {}
        self._item_texture_cache: dict[str, Texture | None] = {}
        if self.mobs is not None:
            drop_setter = getattr(self.mobs, "set_drop_handler", None)
            if callable(drop_setter):
                drop_setter(self.spawn_mob_drops)
            barter_setter = getattr(self.mobs, "set_piglin_barter_handler", None)
            if callable(barter_setter):
                barter_setter(self.handle_piglin_barter_reward)
            audio_setter = getattr(self.mobs, "set_audio", None)
            if callable(audio_setter) and self.audio is not None:
                audio_setter(self.audio)
            explosive_setter = getattr(self.mobs, "set_explosion_controller", None)
            if callable(explosive_setter) and self.explosives is not None:
                explosive_setter(self.explosives)

        # Twelve thin cubes form an unambiguous black edge frame.  Unlike an
        # engine wireframe cube this contains no triangulation diagonals.
        self.selection_outline = Entity(
            name="voxel_selection_outline",
            model=None,
            collider=None,
            enabled=False,
        )
        edge_colour = color.rgba32(0, 0, 0, 235)
        thickness = 0.014
        extent = 1.012
        offset = 0.506
        for y in (-offset, offset):
            for z in (-offset, offset):
                Entity(
                    parent=self.selection_outline, model="cube", collider=None,
                    color=edge_colour, scale=(extent, thickness, thickness),
                    position=(0, y, z),
                )
        for x in (-offset, offset):
            for y in (-offset, offset):
                Entity(
                    parent=self.selection_outline, model="cube", collider=None,
                    color=edge_colour, scale=(thickness, thickness, extent),
                    position=(x, y, 0),
                )
        for x in (-offset, offset):
            for z in (-offset, offset):
                Entity(
                    parent=self.selection_outline, model="cube", collider=None,
                    color=edge_colour, scale=(thickness, extent, thickness),
                    position=(x, 0, z),
                )
        # These untextured edges must use the same CocoaGL-compatible colour
        # shader as item models, rather than Ursina's GLSL-140 default.
        from item_visuals import configure_item_shader
        for edge in self.selection_outline.children:
            configure_item_shader(edge, None)
        crack_paths = _crack_texture_paths()
        self.crack_textures = tuple(
            Texture(str(path), filtering="nearest") for path in crack_paths
        )
        self.break_overlay = Entity(
            name="minecraft_break_overlay",
            model="cube",
            collider=None,
            enabled=False,
            scale=(1.006, 1.006, 1.006),
            color=color.rgba32(255, 255, 255, 245),
            wireframe=not bool(self.crack_textures),
        )
        configure_item_shader(self.break_overlay, None)
        try:
            self.break_overlay.set_transparency(True)
            self.break_overlay.set_depth_write(False)
            self.break_overlay.set_bin("transparent", 25)
        except Exception:
            pass
        crafting_access_setter = getattr(
            self.ui, "set_crafting_access_provider", None
        )
        if callable(crafting_access_setter):
            crafting_access_setter(self.has_live_crafting_table_access)
        furnace_access_setter = getattr(
            self.ui, "set_furnace_access_provider", None
        )
        if callable(furnace_access_setter):
            furnace_access_setter(self._has_live_furnace_access)
        chest_access_setter = getattr(self.ui, "set_chest_access_provider", None)
        if callable(chest_access_setter):
            chest_access_setter(self._has_live_chest_access)
        transient_handler_setter = getattr(
            self.ui, "set_transient_stack_handler", None
        )
        if callable(transient_handler_setter):
            transient_handler_setter(self.handle_transient_stack_remainder)
        self.set_viewmodel(self.viewmodel)
        self._refresh_hotbar()
        self._sync_inventory_ui()
        self._refresh_recipe_ui()
        respawn_setter = getattr(self.ui, "set_respawn_provider", None)
        if callable(respawn_setter):
            respawn_setter(self.respawn_target)
        break_setter = getattr(self.ui, "set_item_break_handler", None)
        if callable(break_setter):
            break_setter(self.handle_item_break)
        for setter_name, handler in (
            ("set_block_change_callback", self.handle_station_block_change),
            ("set_leaf_decay_callback", self.handle_leaf_decay),
            ("set_chorus_collapse_callback", self.handle_chorus_collapse),
            ("set_falling_block_recovery_callback", self.recover_falling_block),
        ):
            setter = getattr(self.world, setter_name, None)
            if callable(setter):
                setter(handler)
        self._last_saved_signature = self._survival_signature()

    @staticmethod
    def _default_survival_path(world: VoxelWorld) -> Path:
        """Keep survival data beside, but separate from, existing world edits."""

        overworld_path: object | None = None
        dimension_states = getattr(world, "_dimension_states", None)
        if isinstance(dimension_states, dict):
            overworld = dimension_states.get("overworld")
            if isinstance(overworld, dict):
                overworld_path = overworld.get("save_path")
        if overworld_path is None:
            overworld_path = getattr(world, "save_path", PROJECT_ROOT / "world_edits.vxe")
        edit_path = Path(overworld_path)
        world_name = edit_path.stem.removesuffix("_edits") or "world"
        return edit_path.with_name(f"{world_name}_survival.vxs")

    def set_viewmodel(self, viewmodel: object | None) -> None:
        self.viewmodel = viewmodel
        equipment_setter = getattr(viewmodel, "set_equipment_provider", None)
        if callable(equipment_setter):
            # Read the current inventory on every refresh, including after a
            # restored inventory replaces the instance created at startup.
            equipment_setter(lambda: self.inventory.equipment_snapshot())
        setter = getattr(viewmodel, "set_held_item", None)
        if callable(setter):
            setter(self.selected_item_key)

    def set_audio(self, audio: object | None) -> None:
        self.audio = audio
        setter = getattr(self.mobs, "set_audio", None)
        if callable(setter):
            setter(audio)

    def set_explosion_controller(self, controller: object | None) -> None:
        self.explosives = controller
        setter = getattr(self.mobs, "set_explosion_controller", None)
        if callable(setter):
            setter(controller)

    def set_atmosphere(self, atmosphere: object | None) -> None:
        self.atmosphere = atmosphere

    def set_door_visuals(self, visuals: object | None) -> None:
        self.door_visuals = visuals

    def explosion_player_target(self, dimension: str) -> object | None:
        if (
            str(dimension) != str(self.world.dimension)
            or getattr(self.world, "_pending_player_respawn", None) is not None
            or not bool(getattr(self.player, "movement_ready", True))
        ):
            return None
        from explosives import RadialDamageTarget

        return RadialDamageTarget(
            self.player,
            (
                float(getattr(self.player, "x", 0.0)),
                float(getattr(self.player, "y", 0.0)) + 0.9,
                float(getattr(self.player, "z", 0.0)),
            ),
        )

    def explosion_mob_targets(self, dimension: str) -> tuple[object, ...]:
        if self.mobs is None or str(dimension) != str(self.world.dimension):
            return ()
        provider = getattr(self.mobs, "explosion_targets", None)
        if not callable(provider):
            provider = getattr(self.mobs, "radial_damage_targets", None)
        if callable(provider):
            return tuple(provider(dimension))
        from explosives import RadialDamageTarget

        return tuple(
            RadialDamageTarget(
                state,
                (
                    float(state.entity.x),
                    float(state.entity.y) + float(state.blueprint.eye_height) * 0.5,
                    float(state.entity.z),
                ),
            )
            for state in getattr(self.mobs, "mobs", ())
            if bool(getattr(state.entity, "enabled", False)) and state.health > 0
        )

    def explosion_block_structure(
        self,
        voxel: tuple[int, int, int],
        block_id: int,
    ) -> object | None:
        """Resolve a blast-touched door or bed into one atomic drop unit."""

        from explosives import ExplodableBlockStructure

        cell = tuple(map(int, voxel))
        selected = int(block_id)
        if selected in self._door_block_ids():
            pair = find_door_pair(
                cell,
                self.world.get_block,
                self._door_block_ids(),
            )
            if pair is not None:
                return ExplodableBlockStructure(
                    cells=pair.cells,
                    drop_voxel=pair.lower,
                    drop_block_id=int(
                        getattr(block_catalog, "OAK_DOOR", selected)
                    ),
                )
        if selected in self._bed_block_ids():
            pair = self._bed_pair_for(cell)
            if pair is not None:
                return ExplodableBlockStructure(
                    cells=pair,
                    drop_voxel=pair[0],
                    drop_block_id=int(getattr(block_catalog, "BED", selected)),
                )
        return None

    def handle_explosion_player_damage(self, event: object) -> object:
        taker = getattr(self.ui, "take_damage", None)
        if not callable(taker):
            return False
        impulse = getattr(self.player, "apply_impulse", None)
        if not callable(impulse):
            impulse = getattr(self.player, "apply_knockback", None)
        if callable(impulse):
            impulse(getattr(event, "knockback", (0.0, 0.0, 0.0)))
        return taker(
            int(getattr(event, "amount", 0)),
            source=str(getattr(event, "source", "Explosion")),
        )

    def handle_explosion_mob_damage(self, event: object) -> bool:
        if self.mobs is None:
            return False
        resolver = getattr(self.mobs, "apply_explosion_damage", None)
        if not callable(resolver):
            resolver = getattr(self.mobs, "damage_explosion_event", None)
        if callable(resolver):
            return bool(resolver(event))
        try:
            from mobs import MobHit

            hit = MobHit(
                getattr(event, "target"),
                float(getattr(event, "distance", 0.0)),
            )
            return bool(
                self.mobs.damage(
                    hit,
                    amount=int(getattr(event, "amount", 0)),
                    provoke=False,
                )
            )
        except (AttributeError, TypeError, ValueError):
            return False

    def handle_explosion_sound(self, event: object) -> bool:
        return self._play_effect(
            str(getattr(event, "key", "tnt.explode")),
            getattr(event, "position", None),
        )

    def handle_item_break(self, _item: str | None = None) -> bool:
        return self._play_effect(
            "item.break",
            (
                float(getattr(self.player, "x", 0.0)),
                float(getattr(self.player, "y", 0.0)) + 0.8,
                float(getattr(self.player, "z", 0.0)),
            ),
        )

    def _load_survival_state(self) -> bool:
        """Restore a valid session, retaining clean defaults after corruption."""

        if not self.survival_path.is_file():
            self._migrate_end_city_rewards()
            self._reconcile_station_provenance()
            return False
        try:
            stack_limits = {
                key: definition.stack_limit
                for key, definition in ITEM_DEFINITIONS.items()
            }
            state = load_survival_state(
                self.survival_path,
                stack_limits=stack_limits,
            )
            slot_records = tuple(getattr(state, "inventory_slots", ()))
            if (
                int(getattr(state, "schema_version", 1)) >= 2
                or slot_records
                or tuple(getattr(state, "migration_overflow", ()))
            ):
                slots: list[ItemStack | None] = [None] * PlayerInventory.SLOT_COUNT
                for record in slot_records:
                    slots[int(record.slot)] = item_stack_from_record(record)
                equipment = {
                    str(record.slot): item_stack_from_record({
                        "item": str(record.item), "count": 1, "damage": int(record.damage),
                        **({"contents": record.contents} if getattr(record, "contents", None) is not None else {}),
                    })
                    for record in getattr(state, "equipment", ())
                }
                overflow = tuple(
                    item_stack_from_record(record)
                    for record in getattr(state, "migration_overflow", ())
                )
                restored_inventory = PlayerInventory(
                    slots=slots,
                    equipment=equipment,
                    selected_hotbar_slot=int(
                        getattr(state, "selected_hotbar_slot", 0)
                    ),
                    migration_overflow=overflow,
                )
            else:
                restored_inventory = PlayerInventory(state.inventory)
            restored_stations = StationStore.from_snapshot(getattr(state, "stations", ()))
        except (OSError, SaveFormatError, TypeError, ValueError) as exc:
            print(f"Voxel survival save ignored: {exc}")
            self._migrate_end_city_rewards()
            self._reconcile_station_provenance()
            return False

        self.inventory = restored_inventory
        self._stations = restored_stations
        self._looted_chests = set(state.looted_chests)
        self._migrate_end_city_rewards()
        self._reconcile_station_provenance()
        self.respawn_point = getattr(state, "respawn_point", None)
        villager_state = getattr(state, "villager_state", None)
        if isinstance(villager_state, dict):
            self._villager_state = villager_state
            self._saved_villager_reputation = dict(villager_state.get("reputation", {}))
        self._saved_enderman_state = getattr(state, "enderman_state", None)
        self._saved_boat_state = getattr(state, "boat_state", None)
        self._pending_player_session = getattr(state, "player_session", None)
        self.ui.health = state.health
        refresh_health = getattr(self.ui, "_update_health_text", None)
        if callable(refresh_health):
            refresh_health()
        self._present_respawn_point()
        return True

    def _migrate_end_city_rewards(self) -> None:
        """Preserve owned loot when old End cities become native structures."""
        from end_city_save_compat import migrate_end_city_survival

        self._stations, self._looted_chests = migrate_end_city_survival(
            self.world, self._station_store(), self._looted_chests,
        )

    def _player_session_snapshot(self) -> PlayerSession | None:
        return (getattr(self, "_pending_player_session", None)
                or capture_player_session(getattr(self, "world", None),
                                          getattr(self, "player", None)))

    def restore_player_session(self) -> bool:
        """Apply the loaded location once, after every runtime owner is ready."""
        saved = getattr(self, "_pending_player_session", None)
        if saved is None:
            return False
        if saved.pending_respawn:
            # Closing while a death destination is loading must retain its
            # bed validation and safe fallback instead of accepting the
            # temporary parked coordinate as a settled living position.
            respawner = getattr(self.world, "begin_player_respawn", None)
            restored = callable(respawner) and respawner(
                saved.dimension, bed_position=saved.respawn_bed,
                on_resolved=getattr(self.ui, "_on_player_respawn_resolved", None))
            self.world._last_overworld_return = saved.overworld_return
        else:
            restorer = getattr(self.world, "restore_player_session", None)
            restored = callable(restorer) and restorer(saved)
        if not restored:
            return False
        crouch = getattr(self.player, "_update_crouch", None)
        if saved.sneaking and callable(crouch):
            crouch(True)
        self.player.rotation_y = saved.yaw
        self.player.pitch = saved.pitch
        camera.rotation_x = saved.pitch
        self._pending_player_session = None
        self._force_raycast = True
        return True

    def _return_to_world_origin(self) -> bool:
        """Explicit Ctrl+Shift+F recovery, independent of bed respawn state."""
        if (bool(getattr(application, "paused", False))
                or bool(getattr(self, "_inventory_open", False))
                or bool(getattr(self.ui, "inventory_open", False))
                or bool(getattr(self.ui, "trade_open", False))
                or not bool(getattr(self.player, "movement_ready", False))):
            return False
        origin = getattr(self.world, "dimension_spawn_position", None)
        restorer = getattr(self.world, "restore_player_session", None)
        if not callable(origin) or not callable(restorer):
            return False
        session = PlayerSession('overworld', tuple(origin('overworld')))
        self._cancel_mining()
        self._cancel_bow_draw()
        self._mine_button_held = False
        self._pending_stronghold_shortcut = None
        self.clear_ender_pearls()
        reset = getattr(self.player, "reset_after_respawn", None)
        if callable(reset):
            reset()
        if not restorer(session):
            return False
        self._pending_player_session = None
        self.player.rotation_y = session.yaw
        self.player.pitch = session.pitch
        camera.rotation_x = session.pitch
        self._force_raycast = True
        self.ui.show_status("Back at world spawn", 1.5)
        return True

    def save_state(self) -> None:
        """Atomically persist spatial inventory, equipment, and session state."""

        transient = self._ui_transient_stack_snapshot()
        persisted_inventory = dict(self.inventory.snapshot())
        for stack in transient:
            persisted_inventory[stack.item] = (
                persisted_inventory.get(stack.item, 0) + stack.count
            )
        save_survival_state(
            self.survival_path,
            persisted_inventory,
            int(getattr(self.ui, "health", 20)),
            self._looted_chests,
            inventory_slots=self.inventory.slot_snapshot(),
            equipment=self.inventory.equipment_snapshot(),
            selected_hotbar_slot=self.inventory.selected_hotbar_slot,
            respawn_point=self.respawn_point,
            villager_state=self._serialize_villager_state(),
            enderman_state=self._serialize_enderman_state(),
            player_session=self._player_session_snapshot(),
            boat_state=self._boat_snapshot(),
            stations=self._station_store().snapshot(),
            migration_overflow=(*self.inventory.migration_overflow, *transient),
            stack_limits={
                key: definition.stack_limit
                for key, definition in ITEM_DEFINITIONS.items()
            },
        )
        self._last_saved_signature = self._survival_signature()

    def _ui_transient_stack_snapshot(self) -> tuple[ItemStack, ...]:
        snapshotter = getattr(self.ui, "transient_stack_snapshot", None)
        if not callable(snapshotter):
            return ()
        return tuple(
            item_stack_from_record(stack)
            for stack in snapshotter()
        )

    def prepare_shutdown(self) -> None:
        """Move cursor/crafting stacks into persistent inventory ownership.

        During ordinary play an over-capacity remainder becomes a physical
        world drop.  A drop created while the application is already tearing
        down cannot be collected, however, so the shutdown handler retains
        such remainders in the inventory's serialized overflow queue instead.
        """

        settle = getattr(getattr(self, "mobs", None), "settle_piglin_barters", None)
        if callable(settle):
            self.inventory.add_stacks(settle())
        recover = getattr(self.ui, "recover_transient_stacks", None)
        if callable(recover):
            def _retain(stack: ItemStack) -> bool:
                self.inventory.add_stacks((stack,))
                return True

            set_handler = getattr(self.ui, "set_transient_stack_handler", None)
            if callable(set_handler):
                set_handler(_retain)
            recover()
        self.clear_ender_pearls()

    def clear_ender_pearls(self) -> int:
        """Clear the player's projectiles and draw state on death/shutdown.

        Retain the existing callback name for UI and extension compatibility.
        The epoch also prevents an in-flight damage callback from resurrecting
        a list of arrows after a respawn has synchronously cleared it.
        """

        pearls = tuple(getattr(self, "_ender_pearls", ()))
        arrows = tuple(getattr(self, "_player_arrows", ()))
        eyes = tuple(getattr(self, "_ender_eyes", ()))
        self._player_projectile_epoch = int(getattr(self, "_player_projectile_epoch", 0)) + 1
        self._cancel_bow_draw()
        for projectile in (*pearls, *arrows, *eyes):
            destroy(projectile.entity)
        self._ender_pearls = []
        self._player_arrows = []
        self._ender_eyes = []
        return len(pearls) + len(arrows) + len(eyes)

    def _survival_signature(self) -> tuple[object, ...]:
        """Return a cheap immutable fingerprint for crash-safe periodic saves."""

        return (
            self._player_session_snapshot(),
            int(getattr(self.inventory, "revision", 0)),
            tuple(
                json.dumps(item_stack_record(stack), sort_keys=True, separators=(",", ":"))
                for stack in self._ui_transient_stack_snapshot()
            ),
            int(getattr(self.ui, "health", 20)),
            frozenset(self._looted_chests),
            json.dumps(self._station_store().snapshot(), sort_keys=True, separators=(",", ":")),
            self.respawn_point,
            json.dumps(
                self._serialize_villager_state(),
                sort_keys=True,
                separators=(",", ":"),
            ),
            json.dumps(self._serialize_enderman_state(), sort_keys=True, separators=(",", ":")),
            json.dumps(self._boat_snapshot(), sort_keys=True, separators=(",", ":")),
        )

    def _boat_snapshot(self) -> dict[str, object] | None:
        controller = getattr(self, "boats", None)
        return (controller.snapshot() if controller is not None
                else getattr(self, "_saved_boat_state", None))

    def _serialize_enderman_state(self) -> dict[str, object] | None:
        manager = getattr(self, "mobs", None)
        controller = getattr(manager, "_enderman_blocks", None)
        if controller is None:
            return getattr(self, "_saved_enderman_state", None)
        state = controller.export_state(manager.mobs)
        self._saved_enderman_state = state
        return state

    def _restore_enderman_state(self) -> None:
        state = getattr(self, "_saved_enderman_state", None)
        manager = getattr(self, "mobs", None)
        getter = getattr(manager, "_enderman_block_controller", None)
        if state is not None and callable(getter):
            getter().import_state(state, manager.mobs)

    def _serialize_villager_state(self) -> dict[str, object]:
        stored = self._villager_state.get("trades", {})
        trades: dict[str, object] = dict(stored) if isinstance(stored, dict) else {}
        for villager_id, ledger in self._trade_ledgers.items():
            snapshot = getattr(ledger, "snapshot", None)
            if not callable(snapshot):
                continue
            trades[villager_id] = {
                "profession": str(getattr(ledger, "profession_key", "")),
                "uses": snapshot(),
            }
        updates = getattr(getattr(self, "mobs", None), "villager_trade_profession_updates", None)
        if callable(updates):
            for villager_id, profession in updates().items():
                previous = trades.get(villager_id)
                if isinstance(previous, dict) and not any(previous.get("uses", {}).values()):
                    trades[villager_id] = {"profession": str(profession), "uses": {}}
        self._villager_state = {"version": 1, "trades": trades}
        reputation_getter = getattr(getattr(self, "mobs", None), "villager_reputation_snapshot", None)
        reputation = (reputation_getter() if callable(reputation_getter)
                      else getattr(self, "_saved_villager_reputation", {}))
        if reputation:
            self._villager_state["reputation"] = reputation
        return self._villager_state

    def _present_respawn_point(self) -> None:
        setter = getattr(self.ui, "set_respawn_point", None)
        if not callable(setter) or self.respawn_point is None:
            return
        point = self.respawn_point
        setter((point.x, point.y, point.z), dimension=point.dimension)

    @property
    def has_flint_and_steel(self) -> bool:
        """Compatibility property derived from the real item inventory."""

        return self.inventory.has("flint_and_steel")

    @has_flint_and_steel.setter
    def has_flint_and_steel(self, available: bool) -> None:
        # Older integrations treated this as a mutable boolean.  Keep those
        # callers working while making the inventory the sole source of truth.
        if bool(available):
            if not self.inventory.has("flint_and_steel"):
                self.inventory.add("flint_and_steel")
        else:
            self.inventory.set_count("flint_and_steel", 0)
        self._sync_inventory_ui()

    @property
    def inventory_counts(self) -> dict[str, int]:
        return self.inventory.snapshot()

    def _sync_inventory_ui(self) -> None:
        model_setter = getattr(self.ui, "set_inventory_model", None)
        if callable(model_setter):
            model_setter(self.inventory)
        setter = getattr(self.ui, "set_inventory", None)
        if callable(setter):
            setter(self.inventory.snapshot())
        if hasattr(self, "selected_index"):
            self._refresh_hotbar()
        if hasattr(self, "_recipe_index"):
            self._refresh_recipe_ui()

    def _refresh_recipe_ui(self) -> None:
        if not CRAFTING_RECIPES:
            return
        self._recipe_index %= len(CRAFTING_RECIPES)
        recipe = CRAFTING_RECIPES[self._recipe_index]
        table_access, furnace_access = self._validate_open_station_context()
        setter = getattr(self.ui, "set_recipe", None)
        if callable(setter):
            setter(
                recipe,
                self._recipe_index,
                len(CRAFTING_RECIPES),
                can_craft=self.inventory.can_craft(
                    recipe,
                    table=table_access,
                    furnace=furnace_access,
                ),
                table_access=table_access,
                furnace_access=furnace_access,
            )

    def _station_is_available(
        self,
        station: tuple[str, int, int, int] | None,
        expected_block: int,
    ) -> bool:
        if (station is None or station[0] != self.world.dimension
                or int(getattr(self.ui, "health", 20)) <= 0
                or getattr(self.world, "_pending_player_respawn", None) is not None):
            return False
        _dimension, x, y, z = station
        if self.world.get_block(x, y, z) != int(expected_block):
            return False
        dx = (float(x) + 0.5) - float(self.player.x)
        dy = (float(y) + 0.5) - (float(self.player.y) + 0.9)
        dz = (float(z) + 0.5) - float(self.player.z)
        return dx * dx + dy * dy + dz * dz <= BLOCK_REACH * BLOCK_REACH

    def has_live_crafting_table_access(self) -> bool:
        """Return whether the currently open 3x3 grid still owns its table."""

        return bool(
            self._inventory_open
            and self._crafting_table_mode
            and self._station_is_available(
                self._crafting_table_station,
                CRAFTING_TABLE,
            )
        )

    def _has_live_furnace_access(self) -> bool:
        return bool(
            self._inventory_open
            and self._furnace_mode
            and self._station_is_available(self._furnace_station, FURNACE)
        )

    def _has_live_chest_access(self) -> bool:
        return bool(self._inventory_open and getattr(self, "_chest_mode", False)
                    and self._station_is_available(getattr(self, "_chest_station", None), getattr(self, "_chest_block_id", CHEST)))

    def _station_store(self) -> StationStore:
        if not hasattr(self, "_stations"):
            self._stations = StationStore()
        return self._stations

    def _reconcile_station_provenance(self) -> None:
        """Migrate placed chests even when an older survival marker is absent."""
        sources = [(str(getattr(self.world, "dimension", "overworld")),
                    getattr(self.world, "modifications", {}))]
        sources.extend((str(dimension), state.get("modifications", {}))
                       for dimension, state in getattr(self.world, "_dimension_states", {}).items()
                       if isinstance(state, Mapping))
        for dimension, modifications in sources:
            for voxel, record in modifications.items():
                if record and record[0] == CHEST:
                    self._looted_chests.add((dimension, *map(int, voxel)))

    def _update_persistent_stations(self, dt: float) -> None:
        changed = self._station_store().tick(dt)
        if getattr(self, "_inventory_open", False) and (
                getattr(self, "_chest_mode", False) or self._furnace_mode or self._crafting_table_mode):
            self._validate_open_station_context()
            refresh = getattr(self.ui, "refresh_station_contents", None)
            if changed and self._furnace_mode and callable(refresh):
                refresh()

    def _release_station_contents(self, dimension: str, voxel: Sequence[int], block_id: int) -> tuple[ItemStack, ...]:
        """Transfer removed station contents into world drops exactly once."""
        key = (str(dimension), *map(int, voxel))
        store = self._station_store()
        existed = store.get(key) is not None
        contents = store.remove(key)
        if block_id == 131:
            receipts = getattr(self, "_removed_portable_stations", set())
            self._removed_portable_stations = receipts
            if not existed and key not in receipts:
                contents = (ItemStack(block_item_key(131)),)
            receipts.add(key)
        elif block_id == 133:
            receipts = getattr(self, "_removed_portable_stations", set())
            self._removed_portable_stations = receipts
            if not existed and key not in receipts:
                contents = (ItemStack("elytra"),)
            receipts.add(key)
        if block_id == CHEST:
            if key not in self._looted_chests and not existed:
                _key, _title, contents = self._generated_chest_loot(
                    SimpleNamespace(voxel=key[1:], dimension=key[0]))
            self._looted_chests.add(key)
        x, y, z = key[1:]
        for stack in contents:
            try:
                self.spawn_item_drop(stack.item, (x + .5, y + .24, z + .5),
                                     count=stack.count, damage=stack.damage,
                                     contents=stack.contents,
                                     dimension=key[0], fallback_block_id=block_id)
            except Exception:
                # Rendering is fallible after the block edit already committed.
                # Spatial inventory retains excess in its saved overflow queue;
                # successful world drops are never returned a second time.
                self.inventory.add_stacks((stack,))
        return contents

    def handle_station_block_change(self, dimension: str, voxel: Sequence[int], old_block: int, new_block: int) -> None:
        if old_block == new_block:
            return
        if new_block == WATER and old_block in (
                block_catalog.VILLAGE_TORCH, block_catalog.VILLAGE_WALL_TORCH):
            stack = ItemStack(block_item_key(block_catalog.VILLAGE_TORCH))
            x, y, z = map(int, voxel)
            try:
                self.spawn_item_drop(stack.item, (x + .5, y + .25, z + .5), dimension=str(dimension))
            except Exception:
                # The water replacement has committed. Preserve the torch if
                # creating its renderer fails instead of undoing fluid flow.
                self.inventory.add_stacks((stack,))
        key = (str(dimension), *map(int, voxel))
        if old_block in (132, 133) and new_block in (132, 133):
            if old_block == 133:
                receipts = getattr(self, "_removed_portable_stations", set())
                self._removed_portable_stations = receipts
                receipts.add(key)
            self._invalidate_item_frames()
            return
        if old_block in (CHEST, FURNACE, 131, 132, 133):
            self._release_station_contents(dimension, voxel, old_block)
            if getattr(self, "_inventory_open", False):
                self._validate_open_station_context()
        if new_block == CHEST:
            # Placement at a former generated coordinate never regenerates loot.
            self._looted_chests.add((str(dimension), *map(int, voxel)))
        if new_block in (131, 132, 133):
            getattr(self, "_removed_portable_stations", set()).discard(key)
        if old_block in (132, 133) or new_block in (132, 133):
            self._invalidate_item_frames()
        if old_block == 135:
            self._notify_end_crystal_destroyed(str(dimension), tuple(map(int, voxel)))
        if new_block == 135:
            getattr(self, "_destroyed_crystal_notifications", set()).discard(key)
        if is_solid_block(old_block) and not is_solid_block(new_block):
            self._release_unsupported_item_frames(str(dimension), tuple(map(int, voxel)))
            self._release_unsupported_banners(str(dimension), tuple(map(int, voxel)))

    def _release_unsupported_banners(self, dimension: str, support: tuple[int, int, int]) -> None:
        """A removed wall releases its own mounted banners once, in any dimension."""
        if dimension != str(self.world.dimension):
            return
        from world_objects import horizontal_facing_vector
        for yaw in range(4):
            normal = horizontal_facing_vector(yaw)
            cell = tuple(int(support[index] + normal[index]) for index in range(3))
            if not self._pearl_cell_is_loaded(cell[0], cell[2]):
                continue
            if (self.world.get_block(*cell) != block_catalog.MAGENTA_WALL_BANNER
                    or int(getattr(self.world, "get_rotation", lambda *_: 0)(*cell)) != yaw):
                continue
            try:
                removed = self.world.set_block(*cell, AIR, 0)
            except (TypeError, ValueError, RuntimeError):
                # An observer may fail after committing the removal. Ownership
                # has still left the wall, so retain the collectible banner.
                removed = self.world.get_block(*cell) == AIR
                if not removed:
                    raise
            if removed:
                self._drop_owned_stack(ItemStack(block_item_key(block_catalog.MAGENTA_WALL_BANNER)),
                                       tuple(value + .5 for value in cell), dimension)

    def _release_unsupported_item_frames(self, dimension: str, support: tuple[int, int, int]) -> None:
        """Check only four loaded wall neighbours after a supporting edit."""
        if dimension != str(self.world.dimension):
            return
        from world_objects import horizontal_facing_vector
        for yaw in range(4):
            normal = horizontal_facing_vector(yaw)
            cell = tuple(int(support[index] + normal[index]) for index in range(3))
            if not self._pearl_cell_is_loaded(cell[0], cell[2]):
                continue
            block_id = self.world.get_block(*cell)
            if (block_id not in (132, 133)
                    or int(getattr(self.world, "get_rotation", lambda *_: 0)(*cell)) != yaw):
                continue
            if self.world.set_block(*cell, AIR, 0):
                self._release_station_contents(dimension, cell, block_id)
                self._drop_owned_stack(ItemStack(block_item_key(132)),
                                       tuple(value + .5 for value in cell), dimension)

    def _validate_open_station_context(self) -> tuple[bool, bool]:
        """Expire access while world-owned container contents remain stored."""

        if (getattr(self, "_chest_mode", False) or self._furnace_mode) and not bool(
                getattr(self.ui, "inventory_open", self._inventory_open)):
            self._inventory_open = False
        table_access = self.has_live_crafting_table_access()
        furnace_access = self._has_live_furnace_access()
        lost_table = self._crafting_table_mode and not table_access
        lost_furnace = self._furnace_mode and not furnace_access
        lost_chest = getattr(self, "_chest_mode", False) and not self._has_live_chest_access()
        if lost_table:
            self._crafting_table_mode = False
            self._crafting_table_station = None
        if lost_furnace:
            self._furnace_mode = False
            self._furnace_station = None
        if lost_chest:
            self._chest_mode = False
            self._chest_station = None
        if lost_table or lost_furnace or lost_chest:
            presenter = getattr(self.ui, "show_inventory", None)
            if callable(presenter):
                presenter(
                    self._inventory_open,
                    crafting_table=False,
                    furnace=False,
                )
            if self._inventory_open:
                station_name = "Crafting Table" if lost_table else "Chest" if lost_chest else "Furnace"
                self.ui.show_status(f"{station_name} is out of reach", 1.0)
        return table_access, furnace_access

    @property
    def selected_block_id(self) -> int:
        # A few third-party integrations used ``selected_index`` as a direct
        # catalogue index.  Preserve that read-only fallback when it disagrees
        # with the authoritative spatial hotbar selection.
        inventory_slot = int(getattr(self.inventory, "selected_hotbar_slot", 0))
        if self.selected_index != inventory_slot and 0 <= self.selected_index < len(BUILDABLE_BLOCK_IDS):
            return BUILDABLE_BLOCK_IDS[self.selected_index]
        key = getattr(self.inventory, "held_item_key", None)
        if key == "water_bucket":
            return WATER
        if key == "lava_bucket":
            return LAVA
        block_id = block_id_from_item(key) if isinstance(key, str) else None
        return AIR if block_id is None else block_id

    @property
    def selected_item_stack(self) -> ItemStack | None:
        return getattr(self.inventory, "selected_stack", None)

    @property
    def selected_item_key(self) -> str | None:
        stack = self.selected_item_stack
        return None if stack is None else stack.item

    @property
    def page_count(self) -> int:
        # Retained for extensions that display the old creative catalogue
        # count. Gameplay selection itself is always the nine spatial slots.
        return math.ceil(len(BUILDABLE_BLOCK_IDS) / self.HOTBAR_SLOTS)

    def update(self) -> None:
        dt = max(0.0, min(float(time.dt), 0.25))
        self._update_stronghold_shortcut()
        self._cooldown_remaining = max(0.0, self._cooldown_remaining - dt)
        self._ender_pearl_cooldown = max(
            0.0, float(getattr(self, "_ender_pearl_cooldown", 0.0)) - dt
        )
        self._chorus_fruit_cooldown = max(
            0.0, float(getattr(self, "_chorus_fruit_cooldown", 0.0)) - dt
        )
        self._raycast_elapsed += dt
        self._update_drops(dt)
        self.boats.update_empty_and_visuals(dt)
        self._update_ender_pearls(dt)
        self._update_ender_eyes(dt)
        self._update_item_frame_visuals(dt)
        self._update_player_arrows(dt)
        self._update_bow_draw(dt)
        self._update_persistent_stations(dt)
        if self.explosives is not None:
            updater = getattr(self.explosives, "update", None)
            if callable(updater):
                updater(dt)
        if self._inventory_open and (self._crafting_table_mode or self._furnace_mode):
            self._validate_open_station_context()
        if self._inventory_open and getattr(self, "_active_trade", None) is not None:
            if self._validate_open_trade_context():
                self._refresh_villager_trade_prices()
        self._autosave_elapsed += dt
        if self._autosave_elapsed >= 15.0:
            self._autosave_elapsed = 0.0
            if self._survival_signature() != self._last_saved_signature:
                try:
                    self.save_state()
                except (OSError, TypeError, ValueError) as exc:
                    print(f"Voxel survival autosave failed: {exc}")

        if not self.player.movement_ready or not bool(mouse.locked):
            self._cancel_mining()
            self.current_hit = None
            self.current_fire_hit = None
            self.current_anchor_hit = None
            self.current_liquid_hit = None
            self.current_mob_hit = None
            self.current_boat_hit = None
            self.selection_outline.enabled = False
            self.ui.clear_target()
            return

        if self._force_raycast or self._raycast_elapsed >= TARGET_RAYCAST_INTERVAL:
            self._refresh_target()
            self._raycast_elapsed = 0.0
            self._force_raycast = False
        self._update_mining(dt)

    def input(self, key: str) -> None:
        # A held attack (including a platform's repeated keydown events) is
        # one swing against a boat. Mining retains its existing hold behavior.
        repeated_boat_attack = False
        if key == "left mouse down":
            repeated_boat_attack = bool(getattr(self, "_boat_attack_button_held", False))
            self._boat_attack_button_held = True
        if key == "f":
            control = any(held_keys[name] for name in ("control", "left control", "right control"))
            shift = any(held_keys[name] for name in ("shift", "left shift", "right shift"))
            if control and shift:
                self._return_to_world_origin()
            return
        if key == "p":
            control = any(held_keys[name] for name in ("control", "left control", "right control"))
            shift = any(held_keys[name] for name in ("shift", "left shift", "right shift"))
            if control and shift and not self._inventory_open:
                self._begin_stronghold_shortcut()
            return
        if key == "f5":
            self.save_state()
            return
        if key == "left mouse up":
            self._boat_attack_button_held = False
            self._mine_button_held = False
            self._cancel_mining()
            return
        if key == "right mouse up":
            self._release_bow()
            return
        if key == "e":
            self._cancel_bow_draw()
            self._inventory_open = not self._inventory_open
            if not self._inventory_open:
                self._active_trade = None
                self._active_trade_source = None
                self._active_trade_context = None
                closer = getattr(self.ui, "hide_villager_trade", None)
                if callable(closer):
                    closer()
            self._crafting_table_mode = False
            self._furnace_mode = False
            self._chest_mode = False
            self._crafting_table_station = None
            self._furnace_station = None
            self._chest_station = None
            self._cancel_mining()
            presenter = getattr(self.ui, "show_inventory", None)
            if callable(presenter):
                presenter(
                    self._inventory_open,
                    crafting_table=False,
                    furnace=False,
                )
            # The UI mutates the shared spatial inventory directly.  Refresh
            # the first-person item after its cursor/grid recovery has
            # finished so closing E cannot leave a stale held-item sprite.
            self._refresh_hotbar()
            locker = getattr(self.player, "set_mouse_locked", None)
            if callable(locker):
                locker(not self._inventory_open)
            self._refresh_recipe_ui()
            return
        if self._inventory_open:
            if self._active_trade is not None:
                if key in {str(value) for value in range(1, 10)}:
                    selector = getattr(self.ui, "select_visible_villager_trade", None)
                    if callable(selector):
                        selector(int(key) - 1)
                elif key in {"up arrow", "scroll up", "down arrow", "scroll down"}:
                    cycler = getattr(self.ui, "cycle_villager_trade", None)
                    if callable(cycler):
                        cycler(-1 if key in {"up arrow", "scroll up"} else 1)
                return
            if key in {"up arrow", "scroll up"}:
                self._cycle_recipe(-1)
            elif key in {"down arrow", "scroll down"}:
                self._cycle_recipe(1)
            elif key in {"left arrow", "page up"}:
                pager = getattr(self.ui, "cycle_inventory_page", None)
                if callable(pager):
                    pager(-1)
            elif key in {"right arrow", "page down"}:
                pager = getattr(self.ui, "cycle_inventory_page", None)
                if callable(pager):
                    pager(1)
            elif key == "c":
                self._craft_selected_recipe()
            elif key == "r":
                self._eat_food()
            return
        if key == "r":
            self._eat_food()
            return
        if key in {str(value) for value in range(1, 10)}:
            self._select_page_slot(int(key) - 1)
            return
        if key == "scroll up":
            self._cycle_selection(1)
            return
        if key == "scroll down":
            self._cycle_selection(-1)
            return
        if key == "tab":
            self._change_page(1)
            return
        if key == "q":
            self._change_page(-1)
            return
        if (
            not bool(mouse.locked)
            or not self.player.movement_ready
            or self._cooldown_remaining > 0.0
        ):
            return

        changed = False
        if key == "left mouse down":
            if repeated_boat_attack and self._targeted_boat() is not None:
                return
            self._cancel_bow_draw()
            self._mine_button_held = True
            # A newly seated mob can move with its hull between target frames.
            # Resolve this actual swing against the current visible body.
            self._refresh_target()
            changed = self._attack_or_mine()
        elif key == "right mouse down":
            self._cancel_mining()
            if self._try_use_boat():
                changed = True
            elif self._try_piglin_barter():
                changed = True
            elif self._try_open_villager_trade():
                changed = True
            elif self._try_insert_end_eye():
                changed = True
            elif self._try_use_item_frame():
                changed = True
            elif self._try_ignite_tnt():
                changed = True
            elif self._try_ignite_nether_portal():
                changed = True
            elif self._try_ignite_fire():
                changed = True
            elif self._try_toggle_door():
                changed = True
            elif self._try_use_bed():
                changed = True
            elif self._try_milk_cow():
                changed = True
            elif self._try_fill_bucket():
                changed = True
            elif self.current_hit is not None and self.current_hit.block_id in (CHEST, getattr(block_catalog, "SHULKER_BOX", 131)):
                changed = self._open_chest(self.current_hit)
            elif self.current_hit is not None and self.current_hit.block_id == CRAFTING_TABLE:
                changed = self._open_crafting_table()
            elif self.current_hit is not None and self.current_hit.block_id == FURNACE:
                changed = self._open_furnace()
            elif self.selected_item_key == "bow":
                self._begin_bow_draw()
                return
            elif self._try_throw_ender_pearl():
                changed = True
            elif self._try_throw_ender_eye():
                changed = True
            else:
                changed = self._place_selected_block()
            if changed:
                self._begin_viewmodel_action("use")

        if changed:
            self._cooldown_remaining = ACTION_COOLDOWN
            self._force_raycast = True

    def _begin_stronghold_shortcut(self) -> bool:
        """Secret Ctrl+Shift+P shortcut, using the normal dimension streamer."""

        if (getattr(self, "_pending_stronghold_shortcut", None) is not None
                or not bool(getattr(self.player, "movement_ready", False))
                or int(getattr(self.ui, "health", 20)) <= 0):
            return False
        states = getattr(self.world, "_dimension_states", {})
        overworld = states.get("overworld", {})
        generator = overworld.get("generator")
        if generator is None and self.world.dimension == "overworld":
            generator = getattr(self.world, "generator", None)
        nearest = getattr(generator, "nearest_stronghold", None)
        streamer = getattr(self.world, "_stream_player_to", None)
        if not callable(nearest) or not callable(streamer):
            return False
        plan = nearest(math.floor(float(self.player.x)), math.floor(float(self.player.z)))
        if plan is None:
            self.ui.show_status("No stronghold found", 1.5)
            return False
        x, y, z = plan.position(0, 1, 17)
        destination = (x + .5, y + .0001, z + .5)
        self._cancel_mining()
        self._mine_button_held = False
        self.clear_ender_pearls()
        if self.world.dimension != "overworld":
            if not self.world.switch_dimension("overworld", destination=destination, portal_travel=False):
                return False
        else:
            streamer(destination)
        self._pending_stronghold_shortcut = (
            plan, int(getattr(self.world, "dimension_revision", 0)),
            int(getattr(self.player, "respawn_revision", 0)),
        )
        self.ui.show_status("Loading the End portal room", 1.5)
        return True

    def _update_stronghold_shortcut(self) -> None:
        pending = getattr(self, "_pending_stronghold_shortcut", None)
        if pending is None:
            return
        plan, revision, respawn_revision = pending
        if (self.world.dimension != "overworld"
                or int(getattr(self.world, "dimension_revision", 0)) != revision
                or int(getattr(self.player, "respawn_revision", 0)) != respawn_revision
                or int(getattr(self.ui, "health", 20)) <= 0):
            self._pending_stronghold_shortcut = None
            return
        from end_portals import EndPortalRing
        ring = EndPortalRing(plan.portal_center)
        loaded = getattr(self.world, "_fluid_cell_loaded", None)
        cells = (*ring.interior, *(cell for cell, _yaw in ring.frames))
        if (not bool(getattr(self.player, "movement_ready", False))
                or callable(loaded) and not all(loaded(cell[0], cell[2]) for cell in cells)):
            return
        # Arrival stays on the room's approach floor, outside the active
        # portal. Respect later buildings when choosing a collision-safe spot.
        safe = getattr(self.world, "_arrival_position_is_safe", None)
        destination = None
        for local_z in (17, 18, 19):
            for local_x in (0, -1, 1, -2, 2, -3, 3, -4, 4):
                x, y, z = plan.position(local_x, 1, local_z)
                point = (x + .5, y + .0001, z + .5)
                if callable(safe) and safe(point):
                    destination = point
                    break
            if destination is not None:
                break
        self._pending_stronghold_shortcut = None
        if destination is None:
            self.ui.show_status("The path to the End portal room is blocked", 2.0)
            return
        edits = tuple((*cell, block_catalog.END_PORTAL_FRAME_EYE, yaw)
                      for cell, yaw in ring.frames)
        edits += tuple((*cell, block_catalog.END_PORTAL, 0) for cell in ring.interior)
        if not self._set_blocks_atomically(edits):
            self.ui.show_status("The End portal could not be activated", 2.0)
            return
        self.world._stream_player_to(destination)
        center = plan.portal_center
        self.player.rotation_y = math.degrees(math.atan2(
            center[0] + .5 - destination[0], center[2] + .5 - destination[2],
        ))
        self.player.pitch = 0.0
        camera.rotation_x = 0.0
        self._force_raycast = True
        self._play_effect("end_portal.eye_place", center)
        self.ui.show_status("End portal fully activated", 2.0)

    def _select_page_slot(self, slot: int) -> None:
        candidate = int(slot)
        if 0 <= candidate < self.HOTBAR_SLOTS:
            if candidate != self.selected_index:
                self._cancel_mining()
                self._cancel_bow_draw()
            self.selected_index = candidate
            self.inventory.selected_hotbar_slot = candidate
            self._refresh_hotbar()

    def _cycle_selection(self, delta: int) -> None:
        self._select_page_slot((self.selected_index + int(delta)) % self.HOTBAR_SLOTS)

    def _change_page(self, delta: int) -> None:
        # The former creative catalogue pages are now the player's actual nine
        # hotbar slots.  Tab/Q remain harmless compatibility controls.
        del delta
        self.ui.show_status("Hotbar slots 1–9", 0.7)

    def _refresh_hotbar(self) -> None:
        if getattr(self, "_bow_draw_stack", None) is not None and not self._bow_draw_is_valid():
            self._cancel_bow_draw()
        self.selected_index = int(getattr(self.inventory, "selected_hotbar_slot", self.selected_index))
        stacks = tuple(getattr(self.inventory, "slots", ()))[: self.HOTBAR_SLOTS]
        spatial_setter = getattr(self.ui, "set_hotbar_stacks", None)
        if callable(spatial_setter):
            spatial_setter(stacks, self.selected_index)
        else:
            # Old UIs still receive the same call shape, populated only with
            # placeable items in the real hotbar.
            block_ids = tuple(
                block_id_from_item(stack.item)
                if stack is not None and block_id_from_item(stack.item) is not None
                else AIR
                for stack in stacks
            )
            legacy_setter = getattr(self.ui, "set_hotbar", None)
            if callable(legacy_setter):
                legacy_setter(
                    block_ids,
                    self.selected_index,
                    0,
                    1,
                    self.inventory.snapshot(),
                )
        selected_setter = getattr(self.ui, "set_selected_block", None)
        if callable(selected_setter):
            selected_setter(self.selected_block_id)
        held_setter = getattr(self.ui, "set_held_item", None)
        if callable(held_setter):
            held_setter(self.selected_item_key)
        view_setter = getattr(getattr(self, "viewmodel", None), "set_held_item", None)
        if callable(view_setter):
            view_setter(self.selected_item_key)
        if getattr(self, "_bow_draw_stack", None) is not None:
            self._present_bow_draw()

    def _begin_viewmodel_action(self, action: str) -> None:
        callback = getattr(getattr(self, "viewmodel", None), f"begin_{action}", None)
        if callable(callback):
            callback()

    def _refresh_target(self) -> None:
        origin = camera.world_position
        direction = camera.forward
        origin_tuple = (origin.x, origin.y, origin.z)
        direction_tuple = (direction.x, direction.y, direction.z)

        from end_crystal_targeting import raycast_end_crystals
        crystal_hit = raycast_end_crystals(
            self.world, origin_tuple, direction_tuple, BLOCK_REACH,
        )

        raw_hit = voxel_dda(
            origin_tuple,
            direction_tuple,
            BLOCK_REACH,
            self.world.get_block,
        )
        if (crystal_hit is not None and (raw_hit is None
                or crystal_hit.distance < raw_hit.distance - 1e-9)):
            raw_hit = crystal_hit
        self.current_liquid_hit = (
            raw_hit if raw_hit is not None and raw_hit.block_id in (WATER, LAVA) else None
        )
        action_hit = voxel_dda(
            origin_tuple,
            direction_tuple,
            BLOCK_REACH,
            self.world.get_block,
            lambda block_id: (
                block_id not in (AIR, WATER, LAVA, NETHER_PORTAL)
                and bool(block_catalog.is_targetable_block(block_id))
            ),
        )
        if (crystal_hit is not None and (action_hit is None
                or crystal_hit.distance < action_hit.distance - 1e-9)):
            action_hit = crystal_hit
        self.current_fire_hit = (
            action_hit if action_hit is not None and action_hit.block_id == block_catalog.FIRE
            else None
        )
        self.current_anchor_hit = action_hit
        if self.current_fire_hit is not None:
            self.current_anchor_hit = voxel_dda(
                origin_tuple, direction_tuple, BLOCK_REACH, self.world.get_block,
                lambda block_id: (
                    block_id not in (AIR, WATER, LAVA, NETHER_PORTAL, block_catalog.FIRE)
                    and bool(block_catalog.is_targetable_block(block_id))
                ),
            )
        if raw_hit is not None and raw_hit.block_id == block_catalog.FIRE:
            through_fire = voxel_dda(
                origin_tuple, direction_tuple, BLOCK_REACH, self.world.get_block,
                lambda block_id: block_id != block_catalog.FIRE
                and bool(block_catalog.is_targetable_block(block_id)),
            )
            self.current_liquid_hit = (
                through_fire if through_fire is not None and through_fire.block_id in (WATER, LAVA)
                else None
            )
        # Bucket pickup can select a liquid surface. Construction/mining use
        # the solid anchor behind liquids and flames; neither is a building
        # support or an unbreakable block target.
        if self.selected_item_key == "empty_bucket" and self.current_liquid_hit is not None:
            self.current_hit = self.current_liquid_hit
        else:
            self.current_hit = self.current_anchor_hit
        self.current_mob_hit = (
            None
            if self.mobs is None
            else self.mobs.raycast(origin_tuple, direction_tuple, BLOCK_REACH)
        )
        self.current_boat_hit = self.boats.raycast(origin_tuple, direction_tuple, BLOCK_REACH)

        block_distance = self.current_anchor_hit.distance if self.current_anchor_hit is not None else math.inf
        mob_distance = self.current_mob_hit.distance if self.current_mob_hit is not None else math.inf
        if (self.current_boat_hit is not None
                and self.current_boat_hit[1] <= min(block_distance, mob_distance) + .02):
            self.selection_outline.enabled = False
            self.ui.clear_target()
            return
        if self.current_mob_hit is not None and mob_distance <= block_distance + 0.02:
            self.selection_outline.enabled = False
            state = self.current_mob_hit.state
            self.ui.set_target_mob(
                state.blueprint.display_name,
                state.health,
                state.blueprint.max_health,
            )
            return

        if self.current_hit is None:
            self.selection_outline.enabled = False
            self.ui.clear_target()
            return

        x, y, z = self.current_hit.voxel
        self.selection_outline.position = Vec3(x + 0.5, y + 0.5, z + 0.5)
        self.selection_outline.enabled = self.current_hit.block_id not in (
            WATER, LAVA, block_catalog.FIRE, block_catalog.END_CRYSTAL,
        )
        self.ui.set_target_block(self.current_hit.block_id)

    def _mob_is_primary_target(self) -> bool:
        if self.current_mob_hit is None:
            return False
        hit = self._mining_target_hit()
        return hit is None or self.current_mob_hit.distance <= hit.distance + 0.02

    def _mining_target_hit(self) -> RaycastHit | None:
        hit = self.current_hit
        if hit is not None and hit.block_id not in (WATER, LAVA, NETHER_PORTAL, block_catalog.FIRE):
            return hit
        return getattr(self, "current_anchor_hit", None)

    def _attack_or_mine(self) -> bool:
        if self._try_reclaim_boat():
            self._mine_button_held = False
            self._cancel_mining()
            self._begin_viewmodel_action("attack")
            return True
        if self._try_hit_end_crystal() or self._try_take_item_frame():
            self._mine_button_held = False
            self._cancel_mining()
            self._begin_viewmodel_action("attack")
            return True
        if self._try_extinguish_fire():
            self._mine_button_held = False
            self._cancel_mining()
            self._begin_viewmodel_action("attack")
            return True
        if self._mob_is_primary_target() and self.mobs is not None:
            self._mine_button_held = False
            self._cancel_mining()
            assert self.current_mob_hit is not None
            name = self.current_mob_hit.state.blueprint.display_name
            held = self.selected_item_stack
            damage = (
                max(1, int(math.ceil(ITEM_DEFINITIONS[held.item].attack_damage)))
                if held is not None
                else 1
            )
            defeated = self.current_mob_hit.state.health <= damage
            changed = self.mobs.damage(self.current_mob_hit, amount=damage)
            if changed:
                if (
                    held is not None
                    and held.damageable
                    and bool(ITEM_DEFINITIONS[held.item].tool_class)
                ):
                    wear = 1 if ITEM_DEFINITIONS[held.item].tool_class == "sword" else 2
                    self._wear_selected(amount=wear, expected=held)
                self._begin_viewmodel_action("attack")
                self.ui.show_status(f"Defeated {name}" if defeated else f"Hit {name}", 0.8)
            return changed
        if self._mining_target_hit() is None:
            self._mine_button_held = False
            self._begin_viewmodel_action("attack")
            return False
        self._begin_mining()
        return False

    def _begin_mining(self) -> bool:
        hit = self._mining_target_hit()
        if hit is None:
            return False
        block_type = BLOCK_TYPES[hit.block_id]
        if not block_type.removable or hit.block_id in DIRECTLY_UNMINEABLE:
            self._mine_button_held = False
            self._cancel_mining()
            self.ui.show_status(f"{block_type.name} cannot be broken", 0.8)
            return False
        key = (self.world.dimension, *hit.voxel, hit.block_id)
        selected_slot = int(getattr(self.inventory, "selected_hotbar_slot", 0))
        selected_stack = self.selected_item_stack
        if (
            key != self._mining_key
            or selected_slot != self._mining_slot
            or selected_stack != self._mining_stack
        ):
            self._cancel_mining()
            self._mining_key = key
            self._mining_elapsed = 0.0
            self._mining_slot = selected_slot
            self._mining_stack = selected_stack
            self._mining_tool = (
                selected_stack.item
                if selected_stack is not None
                and ITEM_DEFINITIONS[selected_stack.item].tool_class
                else None
            )
            self._mining_duration = mining_time_seconds(
                hit.block_id, self._mining_tool
            )
            self.break_overlay.position = Vec3(
                hit.voxel[0] + 0.5,
                hit.voxel[1] + 0.5,
                hit.voxel[2] + 0.5,
            )
            self._show_break_stage(0)
            self._begin_viewmodel_action("mine")
        return True

    def _update_mining(self, dt: float) -> None:
        if (
            not self._mine_button_held
            or self._inventory_open
            or self._cooldown_remaining > 0.0
            or self._mob_is_primary_target()
        ):
            if not self._mine_button_held or self._inventory_open or self._mob_is_primary_target():
                self._cancel_mining()
            return
        hit = self._mining_target_hit()
        if hit is None:
            self._cancel_mining()
            return
        if not self._begin_mining():
            return
        self._mining_elapsed += max(0.0, float(dt))
        duration = max(0.05, self._mining_duration)
        progress = min(1.0, self._mining_elapsed / duration)
        # Vanilla maps positive progress to floor(progress * 10), clamped to
        # destroy_stage_0..9.  Stage 9 remains visible until the break commits.
        self._show_break_stage(min(9, int(progress * 10.0)))
        presenter = getattr(self.ui, "set_mining_progress", None)
        if callable(presenter):
            presenter(hit.block_id, progress, duration)
        if progress >= 1.0:
            if self._mine_target():
                self._cooldown_remaining = ACTION_COOLDOWN
                self._force_raycast = True
                self.current_hit = None
            self._cancel_mining()

    def _show_break_stage(self, stage: int) -> None:
        value = max(0, min(9, int(stage)))
        self._mining_stage = value
        self.break_overlay.enabled = True
        if self.crack_textures:
            self.break_overlay.texture = self.crack_textures[value]
            self.break_overlay.wireframe = False
            self.break_overlay.color = color.rgba32(255, 255, 255, 245)
        else:
            # A local installation is optional for portable/open-asset builds.
            # The outlined fallback still makes continuous mining state visible.
            self.break_overlay.texture = None
            self.break_overlay.wireframe = True
            shade = max(28, 150 - value * 12)
            self.break_overlay.color = color.rgba32(shade, shade, shade, 245)
        # World entities retain Ursina's GLSL-140 default unless configured
        # explicitly. Mining first reveals this overlay on CocoaGL 2.1.
        from item_visuals import configure_item_shader
        configure_item_shader(self.break_overlay, self.break_overlay.texture)

    def _cancel_mining(self) -> None:
        self._mining_key = None
        self._mining_elapsed = 0.0
        self._mining_duration = 0.0
        self._mining_tool = None
        self._mining_slot = None
        self._mining_stack = None
        self._mining_stage = -1
        end_mine = getattr(getattr(self, "viewmodel", None), "end_mine", None)
        if callable(end_mine):
            end_mine()
        if hasattr(self, "break_overlay"):
            self.break_overlay.enabled = False

    def _mine_target(self) -> bool:
        hit = self._mining_target_hit()
        if hit is None:
            return False
        block_type = BLOCK_TYPES[hit.block_id]
        if not block_type.removable or hit.block_id in DIRECTLY_UNMINEABLE:
            return False
        tool = self._mining_tool
        mining_slot = self._mining_slot
        mining_stack = self._mining_stack
        door_pair = (
            find_door_pair(hit.voxel, self.world.get_block, self._door_block_ids())
            if hit.block_id in self._door_block_ids()
            else None
        )
        bed_pair = (
            self._bed_pair_for(hit.voxel)
            if hit.block_id in self._bed_block_ids()
            else None
        )
        if door_pair is not None:
            changed = self._set_blocks_atomically(
                ((*door_pair.lower, AIR, 0), (*door_pair.upper, AIR, 0))
            )
            base_door_id = int(getattr(block_catalog, "OAK_DOOR", hit.block_id))
            drop_block_id = base_door_id
            self._door_states.pop((self.world.dimension, *door_pair.lower), None)
            remover = getattr(getattr(self, "door_visuals", None), "remove", None)
            if callable(remover):
                remover(door_pair.lower)
        elif bed_pair is not None:
            changed = self._set_blocks_atomically(
                ((*bed_pair[0], AIR, 0), (*bed_pair[1], AIR, 0))
            )
            drop_block_id = int(getattr(block_catalog, "BED", hit.block_id))
        else:
            changed = self.world.set_block(*hit.voxel, AIR, 0)
            drop_block_id = hit.block_id
        if changed:
            if hit.block_id in (CHEST, FURNACE, 131, 132, 133):
                self._release_station_contents(self.world.dimension, hit.voxel, hit.block_id)
            drop_stack = None if drop_block_id == 131 else block_drop_stack(drop_block_id, tool, rng=self._drop_rng)
            if drop_stack is not None:
                self._spawn_block_drop(drop_block_id, hit.voxel, drop_stack.item, count=drop_stack.count)
                self.ui.show_status(f"Mined {block_type.name}. Collect the drop.", 0.8)
            elif drop_block_id == 131:
                self.ui.show_status("Mined the shulker box with its contents", 0.8)
            else:
                self.ui.show_status(f"Mined {block_type.name} with the wrong tool", 0.9)
            if (
                mining_slot is not None
                and mining_stack is not None
                and mining_stack.damageable
                and bool(ITEM_DEFINITIONS[mining_stack.item].tool_class)
            ):
                wear = (
                    2
                    if ITEM_DEFINITIONS[mining_stack.item].tool_class == "sword"
                    else 1
                )
                self._wear_slot(mining_slot, amount=wear, expected=mining_stack)
        return changed

    def _play_effect(
        self,
        key: str,
        position: Sequence[float] | None = None,
    ) -> bool:
        callback = getattr(getattr(self, "audio", None), "play_effect", None)
        if not callable(callback):
            return False
        aliases = {
            "block.wooden_door.open": "door.open",
            "block.wooden_door.close": "door.close",
            "entity.tnt.primed": "tnt.primed",
            "entity.generic.explode": "tnt.explode",
        }
        try:
            return bool(callback(aliases.get(str(key), str(key)), position=position))
        except Exception:
            # Audio and position adapters are cosmetic.  A backend failure must
            # not roll back or interrupt an already committed game action.
            return False

    def _wear_slot(
        self,
        slot: int,
        *,
        amount: int = 1,
        expected: ItemStack | None = None,
    ) -> bool:
        result = self.inventory.damage_slot(slot, amount, expected=expected)
        if not result.changed:
            return False
        if result.broke:
            self._play_effect("item.break", (
                float(getattr(self.player, "x", 0.0)),
                float(getattr(self.player, "y", 0.0)) + 0.8,
                float(getattr(self.player, "z", 0.0)),
            ))
            if result.item is not None:
                self.ui.show_status(f"Your {item_display_name(result.item)} broke", 1.1)
        self._sync_inventory_ui()
        return True

    def _wear_selected(
        self,
        *,
        amount: int = 1,
        expected: ItemStack | None = None,
    ) -> bool:
        return self._wear_slot(
            int(getattr(self.inventory, "selected_hotbar_slot", 0)),
            amount=amount,
            expected=expected,
        )

    def _wear_item(self, item: str, amount: int = 1) -> bool:
        """Wear the held matching instance, or the first matching legacy one."""

        selected = self.selected_item_stack
        if selected is not None and selected.item == str(item):
            return self._wear_selected(amount=amount, expected=selected)
        for slot, stack in enumerate(getattr(self.inventory, "slots", ())):
            if stack is not None and stack.item == str(item):
                return self._wear_slot(slot, amount=amount, expected=stack)
        return False

    def _drop_texture(self, block_id: int) -> Texture | None:
        value = int(block_id)
        if value in self._drop_texture_cache:
            return self._drop_texture_cache[value]
        try:
            tile_index = BLOCK_TYPES[value].tiles[3]
            path = PROJECT_ROOT / "assets" / "textures" / "tiles" / f"{TILE_NAMES[tile_index]}.png"
            if not path.is_file():
                return None
            texture = Texture(str(path), filtering="nearest")
            self._drop_texture_cache[value] = texture
            return texture
        except (IndexError, KeyError):
            return None

    def _item_texture(self, item: str, fallback_block_id: int | None = None) -> Texture | None:
        key = str(item)
        if key in self._item_texture_cache:
            return self._item_texture_cache[key]
        path = ITEM_TEXTURE_PATHS.get(key)
        from item_visuals import BLOCK_ITEM_SPRITE_KEYS
        sprite_key = BLOCK_ITEM_SPRITE_KEYS.get(block_id_from_item(key))
        if sprite_key is not None:
            path = ITEM_TEXTURE_PATHS.get(sprite_key, path)
        if path is not None and Path(path).is_file():
            try:
                texture = Texture(str(path), filtering="nearest")
                self._item_texture_cache[key] = texture
                return texture
            except (OSError, TypeError, ValueError):
                pass
        block_id = block_id_from_item(key)
        texture = self._drop_texture(
            fallback_block_id if block_id is None else block_id
        ) if (block_id is not None or fallback_block_id is not None) else None
        self._item_texture_cache[key] = texture
        return texture

    def spawn_item_drop(
        self,
        item: str,
        position: Sequence[float],
        *,
        count: int = 1,
        damage: int = 0,
        contents: tuple[ItemStack | None, ...] | None = None,
        dimension: str | None = None,
        horizontal_velocity: Sequence[float] = (0.0, 0.0),
        fallback_block_id: int | None = None,
    ) -> DroppedItem:
        """Spawn one shared physical pickup for block, mob, or explosion loot."""

        stack = ItemStack(str(item), max(1, int(count)), int(damage), contents)
        x, y, z = map(float, position)
        try:
            velocity_x, velocity_z = map(float, horizontal_velocity)
        except (TypeError, ValueError) as exc:
            raise ValueError("Drop horizontal velocity must contain x and z") from exc
        block_id = block_id_from_item(stack.item)
        # Material pickups use the real item sprite; an ore's fallback block
        # must never turn its raw iron/coal drop into another textured cube.
        from item_visuals import BLOCK_ITEM_SPRITE_KEYS
        if block_id is not None and block_id not in BLOCK_ITEM_SPRITE_KEYS:
            from item_visuals import make_block_item_mesh

            model = make_block_item_mesh(block_id)
            texture = self._item_texture("__block_atlas__")
            if texture is None and ATLAS_PATH.is_file():
                texture = Texture(str(ATLAS_PATH), filtering="nearest")
                self._item_texture_cache["__block_atlas__"] = texture
            size = .19 if BLOCK_TYPES[block_id].shape == "skull" else .25
        else:
            model = "quad"
            texture = self._item_texture(stack.item, fallback_block_id)
            size = .30
        entity = Entity(
            name=f"dropped_{stack.item}",
            model=None,
            texture=texture,
            collider=None,
            position=(x, y, z),
            scale=(size, size, size),
            color=color.rgba32(255, 255, 255, 255),
            double_sided=True,
        )
        from item_visuals import assign_item_model, configure_item_shader
        assign_item_model(entity, model)
        configure_item_shader(entity, texture, brightness=float(getattr(self.world, "world_brightness", 1.0)))
        dropped = DroppedItem(
            item=stack.item,
            entity=entity,
            dimension=str(dimension or self.world.dimension),
            base_y=y,
            count=stack.count,
            damage=stack.damage,
            contents=stack.contents,
            horizontal_velocity=(velocity_x, velocity_z),
        )
        self._drops.append(dropped)
        return dropped

    def handle_leaf_decay(self, position: tuple[int, int, int], leaf_id: int) -> None:
        """Use the native no-tool leaf loot pools for existing item types."""

        seed = int(getattr(getattr(self.world, "generator", None), "seed", WORLD_SEED))
        x, y, z = map(int, position)
        rng = random.Random(seed ^ (x * 73856093) ^ (y * 19349663) ^ (z * 83492791) ^ 0x1EAFD3CA)
        where = (x + 0.5, y + 0.35, z + 0.5)
        if rng.random() < 0.02:
            self.spawn_item_drop("stick", where, count=rng.randint(1, 2), dimension=self.world.dimension)
        if leaf_id in (block_catalog.LEAVES, block_catalog.DARK_LEAVES) and rng.random() < 0.005:
            self.spawn_item_drop("apple", where, dimension=self.world.dimension)

    def handle_chorus_collapse(self, position: tuple[int, int, int], block_id: int,
                               *, dimension: str | None = None) -> None:
        """Detached stems release fruit; flowers release their collectible block."""
        item = block_drop_item(block_id)
        if item is not None:
            x, y, z = position
            self._drop_owned_stack(ItemStack(item), (x + .5, y + .35, z + .5),
                                   str(dimension or self.world.dimension))

    def recover_falling_block(self, block_id: int, count: int) -> bool:
        """Persist material when building has sealed every landing cell."""

        slots = list(self.inventory._slots)
        overflow = list(self.inventory._overflow)
        revision = self.inventory._revision
        signature = self._last_saved_signature
        self.inventory.add(block_item_key(block_id), count)
        try:
            # A pending world save may be part of a dimension switch or app
            # shutdown. Confirm durable ownership before the body is retired.
            self.save_state()
        except (OSError, TypeError, ValueError):
            self.inventory._slots = slots
            self.inventory._overflow = overflow
            self.inventory._revision = revision
            self._last_saved_signature = signature
            raise
        return True

    def handle_transient_stack_remainder(self, stack: ItemStack) -> DroppedItem:
        """World-drop fallback for cursor/crafting items when inventory is full."""

        if not isinstance(stack, ItemStack):
            raise TypeError("Transient inventory remainder must be an ItemStack")
        dropped = self.spawn_item_drop(
            stack.item,
            (
                float(getattr(self.player, "x", 0.0)),
                float(getattr(self.player, "y", 0.0)) + 0.65,
                float(getattr(self.player, "z", 0.0)),
            ),
            count=stack.count,
            damage=stack.damage,
            contents=stack.contents,
            dimension=self.world.dimension,
            horizontal_velocity=(
                self._drop_rng.uniform(-0.45, 0.45),
                self._drop_rng.uniform(-0.45, 0.45),
            ),
        )
        self.ui.show_status(
            f"Inventory full. Dropped {stack.display_name}.",
            1.1,
        )
        return dropped

    # Descriptive public alias for external inventory surfaces.
    drop_transient_stack = handle_transient_stack_remainder

    def handle_exploded_block(self, event: object) -> DroppedItem | None:
        """ExplosionController callback: turn an actually removed block into loot."""

        block_id = int(getattr(event, "block_id"))
        voxel = tuple(map(int, getattr(event, "voxel")))
        active_dimension = str(
            getattr(getattr(self, "world", None), "dimension", "overworld")
        )
        dimension = str(getattr(event, "dimension", active_dimension))
        if block_id == int(getattr(block_catalog, "OAK_DOOR", -1)):
            getattr(self, "_door_states", {}).pop((dimension, *voxel), None)
            remover = getattr(getattr(self, "door_visuals", None), "remove", None)
            if callable(remover) and dimension == active_dimension:
                remover(voxel)
        # Liquids are collected through buckets, never as unplaceable raw
        # ``block:<id>`` inventory records. Portal material likewise has no
        # legitimate survival item form.
        if block_id in (WATER, LAVA, NETHER_PORTAL):
            return None
        if block_id in (CHEST, FURNACE, 131, 132, 133):
            self._release_station_contents(dimension, voxel, block_id)
        if block_id == 131:
            return None
        if block_id == 135:
            self._notify_end_crystal_destroyed(dimension, voxel)
            return None
        item = block_drop_item(block_id, None)
        if item is None:
            return None
        x, y, z = voxel
        return self.spawn_item_drop(
            item,
            (float(x) + 0.5, float(y) + 0.24, float(z) + 0.5),
            dimension=dimension,
            horizontal_velocity=(
                self._drop_rng.uniform(-0.8, 0.8),
                self._drop_rng.uniform(-0.8, 0.8),
            ),
            fallback_block_id=block_id,
        )

    # A descriptive alias for runtime wiring code.
    spawn_exploded_block_drop = handle_exploded_block

    def handle_piglin_barter_reward(
        self, stack: ItemStack, position: Sequence[float], dimension: str,
    ) -> DroppedItem | None:
        """Deliver one accepted barter stack through the shared pickup owner."""

        try:
            return self.spawn_item_drop(
                stack.item, position, count=stack.count, damage=stack.damage,
                contents=stack.contents, dimension=str(dimension),
                horizontal_velocity=(self._drop_rng.uniform(-.4, .4),
                                     self._drop_rng.uniform(-.4, .4)),
            )
        except Exception:
            self.inventory.add_stacks((stack,))
            return None

    def _targeted_boat(self, *, for_boarding=False):
        controller = getattr(self, "boats", None)
        if controller is None:
            return None
        origin, direction = camera.world_position, camera.forward
        origin_tuple = (origin.x, origin.y, origin.z)
        direction_tuple = (direction.x, direction.y, direction.z)
        hit = controller.raycast(origin_tuple, direction_tuple, BLOCK_REACH)
        if hit is None:
            return None
        # Use an immediate voxel query so a boat behind a wall can never be
        # boarded or reclaimed through a stale cached selection.
        anchor = voxel_dda(origin_tuple, direction_tuple, BLOCK_REACH,
                           self.world.get_block,
                           lambda block: block not in (AIR, WATER, LAVA)
                           and bool(block_catalog.is_targetable_block(block)))
        mob = None if self.mobs is None else self.mobs.raycast(
            origin_tuple, direction_tuple, BLOCK_REACH)
        # A rear passenger does not occupy the player's front seat. Right-use
        # may select their own hull; an unrelated mob still obstructs boarding.
        # Attacks keep normal nearest-body selection and never pass a wall.
        if (for_boarding and mob is not None
                and getattr(mob.state, "_boat_passenger_id", None) == hit[0].id
                and controller.mob_is_passenger(mob.state)):
            mob = None
        limit = min(anchor.distance if anchor is not None else math.inf,
                    mob.distance if mob is not None else math.inf)
        return hit[0] if hit[1] <= limit + .02 else None

    def _try_use_boat(self) -> bool:
        controller = getattr(self, "boats", None)
        if controller is None:
            return False
        boat = self._targeted_boat(for_boarding=True)
        if boat is not None:
            if not controller.board(boat):
                self.ui.show_status("No room to board", 1.)
            return True
        if self.selected_item_key != "boat":
            return False
        if controller.is_riding:
            self.ui.show_status("Get out of the boat first", 1.)
            return True
        origin, direction = camera.world_position, camera.forward
        hit = voxel_dda((origin.x, origin.y, origin.z),
                        (direction.x, direction.y, direction.z),
                        BLOCK_REACH, self.world.get_block)
        position = (None if hit is None else
                    controller.physics.placement_position(hit.voxel, hit.normal))
        if position is None:
            self.ui.show_status("Place the boat on water, lava or clear ground", 1.2)
            return True
        boat = controller.place(position, float(self.player.rotation_y))
        if boat is None:
            self.ui.show_status("There is no room for a boat here", 1.2)
            return True
        if not self._remove_held_item("boat"):
            controller.remove(boat)
            return True
        self._refresh_hotbar()
        self._sync_inventory_ui()
        self.ui.show_status("Boat placed. Use it to board.", 1.8)
        return True

    def _try_reclaim_boat(self) -> bool:
        boat = self._targeted_boat()
        if boat is None:
            return False
        from boat_physics import BOAT_BREAK_HITS
        hits = self.boats.hit(boat)
        if hits < BOAT_BREAK_HITS:
            self.ui.show_status(f"Hit the boat ({hits}/{BOAT_BREAK_HITS})", .8)
            return True
        if self.boats.ridden is boat and not self.boats.dismount():
            return True
        if self.inventory.available_capacity("boat") < 1:
            # The third swing still breaks a boat with a full inventory.
            # Create its ordinary physical pickup before relinquishing hull
            # ownership; a renderer/spawn failure leaves the hull recoverable.
            x, y, z = boat.position
            try:
                dropped = self.spawn_item_drop(
                    "boat", (x, y + .35, z), count=1, dimension=boat.dimension,
                )
                if dropped is None:
                    raise ValueError("boat pickup was not created")
            except Exception:
                self.ui.show_status("Cannot pick up the boat right now", 1.2)
                return True
            if not self.boats.remove(boat):
                # Defensive rollback if a custom controller refuses removal.
                if dropped in getattr(self, "_drops", ()):
                    self._drops.remove(dropped)
                destroy(dropped.entity)
                return True
            self.ui.show_status("Boat broken. Pick it up from the ground.", 1.2)
            return True
        # Boats are unstackable: reserve the exact slot used for this pickup.
        # A saved passenger can still be waiting for a streamed/pool actor, in
        # which case removal must keep its hull and roll back this one item.
        pickup_slot = next((index for index, stack in enumerate(self.inventory.slots)
                            if stack is None), None)
        if pickup_slot is None or self.inventory.insert(
                ItemStack("boat"), preferred_slots=(pickup_slot,), allow_partial=False) is not None:
            return True
        if not self.boats.remove(boat):
            self.inventory.extract_slot(pickup_slot, 1)
            self._refresh_hotbar()
            self._sync_inventory_ui()
            self.ui.show_status("The boat is waiting for its passenger", 1.2)
            return True
        self._refresh_hotbar()
        self._sync_inventory_ui()
        self.ui.show_status("Boat collected", .9)
        return True

    def _try_piglin_barter(self) -> bool:
        hit = getattr(self, "current_mob_hit", None)
        if (self.selected_item_key != "gold_ingot" or hit is None
                or not self._mob_is_primary_target()
                or float(getattr(hit, "distance", float("inf"))) > BLOCK_REACH
                or getattr(getattr(hit.state, "blueprint", None), "key", "") != "piglin"):
            return False
        starter = getattr(self.mobs, "start_piglin_barter", None)
        if not callable(starter):
            return False
        accepted = starter(hit.state, self.inventory, int(self.inventory.selected_hotbar_slot))
        if accepted:
            self._sync_inventory_ui()
            self.ui.show_status("The piglin examines the gold ingot", 1.4)
        else:
            self.ui.show_status("This piglin is busy", 1.0)
        # A refusal still consumes the interaction, so it cannot place or use
        # a different object behind the targeted piglin.
        return True

    def spawn_mob_drops(self, event: object) -> tuple[DroppedItem, ...]:
        """MobManager callback with small Vanilla-style per-species loot rolls."""

        species = str(getattr(event, "species", event))
        position = getattr(event, "position", None)
        if position is None:
            return ()
        dimension = str(getattr(event, "dimension", self.world.dimension))
        tables: Mapping[str, tuple[tuple[str, int, int], ...]] = {
            "cow": (("raw_beef", 1, 3), ("leather", 0, 2)),
            "pig": (("raw_porkchop", 1, 3),),
            "sheep": (("raw_mutton", 1, 2), (block_item_key(block_catalog.WOOL), 1, 1)),
            "chicken": (("raw_chicken", 1, 1), ("feather", 0, 2)),
            "cat": (("string", 0, 2),),
            "zombie": (("rotten_flesh", 0, 2),),
            "skeleton": (("bone", 0, 2), ("arrow", 0, 2)),
            "spider": (("string", 0, 2),),
            "wither_skeleton": (("bone", 0, 2), ("coal", 0, 1)),
            "wither": (("nether_star", 1, 1),),
            "creeper": (("gunpowder", 0, 2),),
            "enderman": (("ender_pearl", 0, 1),),
            "shulker": (("shulker_shell", 0, 1),),
            # Snapshot-9's ordinary Piglin table is empty.  Zombified Piglins
            # keep their two common 0..1 rolls; the rare player-kill ingot roll
            # is omitted because this compact table has no looting/chance layer.
            "piglin": (),
            "zombified_piglin": (("rotten_flesh", 0, 1), ("gold_nugget", 0, 1)),
            "hoglin": (("raw_porkchop", 2, 4), ("leather", 0, 1)),
            "zoglin": (("rotten_flesh", 1, 3),),
            "magma_cube": (("magma_cream", 0, 1),),
            "strider": (("string", 2, 5),),
            "blaze": (("blaze_rod", 0, 1),),
            "iron_golem": (("iron_ingot", 3, 5), ("poppy", 0, 2)),
        }
        rolls = list(tables.get(species, ()))
        if species == "spider" and (
            str(getattr(event, "cause", "")) == "player"
            or getattr(event, "source", None) is getattr(self, "player", object())
        ):
            # Native loot rolls -1..1, clamping non-positive quantities to no
            # drop: one eye on a third of player kills, including bow kills.
            rolls.append(("spider_eye", -1, 1))
        if species == "wither_skeleton" and self._drop_rng.random() < .025:
            rolls.append(("wither_skeleton_skull", 1, 1))
        # The smallest magma cubes never drop cream in Java.
        if species == "magma_cube" and int(getattr(event, "size", 2)) <= 1:
            rolls.clear()
        created: list[DroppedItem] = []
        for item, minimum, maximum in rolls:
            count = self._drop_rng.randint(minimum, maximum)
            if count <= 0 or item not in ITEM_DEFINITIONS:
                continue
            try:
                dropped = self.spawn_item_drop(
                    item,
                    position,
                    count=count,
                    dimension=dimension,
                    horizontal_velocity=(
                        self._drop_rng.uniform(-0.65, 0.65),
                        self._drop_rng.uniform(-0.65, 0.65),
                    ),
                )
            except Exception:
                # A renderer/backend failure for one pickup must not abort a
                # mob death or suppress the remaining independent loot rolls.
                # MobManager delivers each death event at most once, so this
                # handler intentionally contains per-pickup failures locally.
                continue
            created.append(dropped)
        extras: list[ItemStack] = []
        carried = int(getattr(event, "carried_block", AIR))
        if species == "enderman" and carried != AIR:
            from enderman_blocks import ENDERMAN_CARRY_BLOCKS
            if carried in ENDERMAN_CARRY_BLOCKS:
                extras.append(ItemStack(block_item_key(carried)))
        if species == "piglin":
            from piglin_barter import piglin_gold_equipment_drops
            extras.extend(piglin_gold_equipment_drops(getattr(event, "equipment", ()), self._drop_rng))
        for stack in extras:
            dropped = self.handle_piglin_barter_reward(stack, position, dimension)
            if dropped is not None:
                created.append(dropped)
        return tuple(created)

    handle_mob_drop = spawn_mob_drops

    def _spawn_block_drop(
        self,
        block_id: int,
        voxel: tuple[int, int, int],
        item: str | None = None,
        *,
        count: int = 1,
    ) -> None:
        drop_item = item or block_item_key(block_id)
        x, y, z = voxel
        self.spawn_item_drop(
            drop_item,
            (x + 0.5, y + 0.24, z + 0.5),
            count=count,
            fallback_block_id=block_id,
            horizontal_velocity=(
                self._drop_rng.uniform(-0.35, 0.35),
                self._drop_rng.uniform(-0.35, 0.35),
            ),
        )

    def _update_drops(self, dt: float) -> None:
        retained: list[DroppedItem] = []
        inventory_changed = False
        for dropped in self._drops:
            same_dimension = dropped.dimension == self.world.dimension
            dropped.entity.enabled = same_dimension
            if not same_dimension:
                retained.append(dropped)
                continue
            dropped.entity.set_shader_input(
                "item_brightness", float(getattr(self.world, "world_brightness", 1.0))
            )
            dropped.age += max(0.0, float(dt))
            if dropped.age >= 300.0:
                destroy(dropped.entity)
                continue

            block_x = math.floor(float(dropped.entity.x))
            block_y = math.floor(float(dropped.base_y))
            block_z = math.floor(float(dropped.entity.z))
            local_block = self.world.get_block(block_x, block_y, block_z)
            overlap_query = getattr(self.world, "fluid_overlap_fraction", None)

            def touches_liquid(fluid: int) -> bool:
                if callable(overlap_query):
                    half = 0.115
                    return float(
                        overlap_query(
                            (
                                float(dropped.entity.x) - half,
                                float(dropped.base_y) - half,
                                float(dropped.entity.z) - half,
                            ),
                            (
                                float(dropped.entity.x) + half,
                                float(dropped.base_y) + half,
                                float(dropped.entity.z) + half,
                            ),
                            fluid,
                        )
                    ) > 1.0e-6
                return local_block == fluid

            if touches_liquid(LAVA):
                destroy(dropped.entity)
                continue

            in_water = touches_liquid(WATER)
            surface_query = getattr(self.world, "fluid_surface_y_at", None)
            current_query = getattr(self.world, "fluid_current_at", None)
            if in_water:
                surface = (
                    surface_query(
                        float(dropped.entity.x), block_y, float(dropped.entity.z), WATER
                    )
                    if callable(surface_query)
                    else float(block_y) + 0.9
                )
                target_y = (float(surface) if surface is not None else block_y + 0.9) + 0.03
                dropped.vertical_velocity += (target_y - dropped.base_y) * 14.0 * dt
                dropped.vertical_velocity *= max(0.0, 1.0 - 5.5 * dt)
                current = (
                    current_query(block_x, block_y, block_z, WATER)
                    if callable(current_query)
                    else (0.0, 0.0, 0.0)
                )
                vx, vz = dropped.horizontal_velocity
                vx += float(current[0]) * 4.2 * dt
                vz += float(current[2]) * 4.2 * dt
                drag = max(0.0, 1.0 - 2.8 * dt)
                dropped.horizontal_velocity = (vx * drag, vz * drag)
            else:
                dropped.vertical_velocity = max(
                    -22.0,
                    dropped.vertical_velocity - 18.0 * max(0.0, float(dt)),
                )
                vx, vz = dropped.horizontal_velocity
                drag = max(0.0, 1.0 - 4.5 * dt)
                dropped.horizontal_velocity = (vx * drag, vz * drag)

            velocity_x, velocity_z = dropped.horizontal_velocity
            candidate_x = float(dropped.entity.x) + velocity_x * dt
            candidate_z = float(dropped.entity.z) + velocity_z * dt
            solid_query = getattr(self.world, "is_solid", None)
            horizontally_blocked = (
                bool(solid_query(candidate_x, dropped.base_y, candidate_z))
                if callable(solid_query)
                else self.world.get_block(candidate_x, dropped.base_y, candidate_z)
                not in (AIR, WATER, LAVA, NETHER_PORTAL)
            )
            if not horizontally_blocked:
                dropped.entity.x = candidate_x
                dropped.entity.z = candidate_z
            else:
                dropped.horizontal_velocity = (0.0, 0.0)

            # Use bounded substeps so a long frame cannot tunnel the small item
            # cube through a one-block floor.
            travel = dropped.vertical_velocity * max(0.0, float(dt))
            substeps = max(1, int(math.ceil(abs(travel) / 0.20)))
            step = travel / substeps
            grounded = False
            for _ in range(substeps):
                candidate_y = dropped.base_y + step
                block_x = math.floor(float(dropped.entity.x))
                block_y = math.floor(candidate_y - 0.125)
                block_z = math.floor(float(dropped.entity.z))
                solid_query = getattr(self.world, "is_solid", None)
                blocked = (
                    bool(solid_query(block_x, block_y, block_z))
                    if callable(solid_query)
                    else self.world.get_block(block_x, block_y, block_z) not in (
                        AIR,
                        WATER,
                        LAVA,
                        NETHER_PORTAL,
                    )
                )
                if blocked:
                    dropped.base_y = float(block_y) + 1.125
                    dropped.vertical_velocity = 0.0
                    grounded = True
                    break
                dropped.base_y = candidate_y
            dropped.entity.rotation_y = (dropped.entity.rotation_y + 95.0 * dt) % 360.0
            bob = math.sin(dropped.age * 3.0) * 0.055 if grounded or in_water else 0.0
            dropped.entity.y = dropped.base_y + bob
            dx = float(dropped.entity.x) - float(self.player.x)
            dy = float(dropped.entity.y) - (float(self.player.y) + 0.75)
            dz = float(dropped.entity.z) - float(self.player.z)
            if dropped.age >= 0.25 and dx * dx + dy * dy + dz * dz <= 2.25:
                original_count = dropped.count
                remainder = self.inventory.insert(
                    ItemStack(dropped.item, dropped.count, dropped.damage, dropped.contents)
                )
                collected = original_count - (0 if remainder is None else remainder.count)
                if collected <= 0:
                    retained.append(dropped)
                    continue
                inventory_changed = True
                if remainder is not None:
                    dropped.count = remainder.count
                    retained.append(dropped)
                else:
                    destroy(dropped.entity)
                suffix = f" ×{collected}" if collected > 1 else ""
                self.ui.show_status(
                    f"Collected {item_display_name(dropped.item)}{suffix}",
                    0.65,
                )
                continue
            retained.append(dropped)
        self._drops = retained
        if inventory_changed:
            self._sync_inventory_ui()

    def _bow_draw_is_valid(self) -> bool:
        """A draw belongs to the same exact bow, slot and playable world."""

        stack = getattr(self, "_bow_draw_stack", None)
        return bool(
            stack is not None
            and stack.item == "bow"
            and self.selected_item_stack is stack
            and int(self.inventory.selected_hotbar_slot) == self._bow_draw_slot
            and self._pearl_world_token() == self._bow_draw_world
            and not bool(getattr(self, "_inventory_open", False))
            and bool(getattr(mouse, "locked", False))
            and bool(getattr(self.player, "movement_ready", False))
            and int(getattr(self.ui, "health", 20)) > 0
            and getattr(self.world, "_pending_player_respawn", None) is None
        )

    def _present_bow_draw(self) -> None:
        presenter = getattr(getattr(self, "viewmodel", None), "set_bow_charge", None)
        if callable(presenter):
            presenter(min(1.0, float(getattr(self, "_bow_draw_elapsed", 0.0))))

    def _cancel_bow_draw(self) -> None:
        drawing = getattr(self, "_bow_draw_stack", None) is not None
        self._bow_draw_stack = None
        self._bow_draw_slot = None
        self._bow_draw_world = None
        self._bow_draw_elapsed = 0.0
        presenter = getattr(getattr(self, "viewmodel", None), "set_bow_charge", None)
        if drawing and callable(presenter):
            presenter(None)

    def _begin_bow_draw(self) -> bool:
        if getattr(self, "_bow_draw_stack", None) is not None:
            return self._bow_draw_is_valid()
        stack = self.selected_item_stack
        if stack is None or stack.item != "bow":
            return False
        self._bow_draw_stack = stack
        self._bow_draw_slot = int(self.inventory.selected_hotbar_slot)
        self._bow_draw_world = self._pearl_world_token()
        self._bow_draw_elapsed = 0.0
        if not self._bow_draw_is_valid():
            self._cancel_bow_draw()
            return False
        if not self.inventory.has("arrow"):
            self._cancel_bow_draw()
            self.ui.show_status("No arrows in your inventory", 0.8)
            return False
        self._mine_button_held = False
        self._cancel_mining()
        self._present_bow_draw()
        return True

    def _update_bow_draw(self, dt: float) -> None:
        if getattr(self, "_bow_draw_stack", None) is None:
            return
        if not self._bow_draw_is_valid() or not self.inventory.has("arrow"):
            self._cancel_bow_draw()
            return
        self._bow_draw_elapsed = min(
            1.0, self._bow_draw_elapsed + max(0.0, min(float(dt), 0.25))
        )
        self._present_bow_draw()

    def _release_bow(self) -> bool:
        """Commit exactly one arrow and one bow use after a valid held draw."""

        valid = self._bow_draw_is_valid()
        stack = getattr(self, "_bow_draw_stack", None)
        slot = getattr(self, "_bow_draw_slot", None)
        draw_world = getattr(self, "_bow_draw_world", None)
        lifecycle_epoch = int(getattr(self, "_player_projectile_epoch", 0))
        charge_time = float(getattr(self, "_bow_draw_elapsed", 0.0))
        # Vanilla bow power is quadratic, reaches full strength after one
        # second and rejects an accidental click without meaningful drawing.
        power = min(1.0, (charge_time * charge_time + 2.0 * charge_time) / 3.0)
        self._cancel_bow_draw()
        if not valid or stack is None or slot is None or power < 0.1:
            return False
        if not self.inventory.has("arrow"):
            self.ui.show_status("No arrows in your inventory", 0.8)
            return False
        from player_projectiles import PlayerArrowProjectile, create_arrow_entity

        try:
            origin = tuple(float(value) for value in camera.world_position)
            direction = tuple(float(value) for value in camera.forward)
            length = math.sqrt(sum(value * value for value in direction))
            if length <= 1e-9 or not all(math.isfinite(value) for value in (*origin, *direction)):
                return False
            direction = tuple(value / length for value in direction)
            if is_solid_block(self._pearl_collision_block(*(math.floor(v) for v in origin))):
                return False
            entity = create_arrow_entity(
                origin, direction,
                brightness=float(getattr(getattr(self, "mobs", None), "world_brightness", 1.0)),
            )
        except Exception:
            return False
        # Renderer setup occurs before the inventory commit.  Revalidate the
        # captured stack in case a renderer or extension callback changed it.
        if (self.selected_item_stack is not stack
            or int(self.inventory.selected_hotbar_slot) != slot
            or self._pearl_world_token() != draw_world
            or int(getattr(self, "_player_projectile_epoch", 0)) != lifecycle_epoch
            or not bool(getattr(mouse, "locked", False))
            or not bool(getattr(self.player, "movement_ready", False))
            or bool(getattr(self, "_inventory_open", False))
            or int(getattr(self.ui, "health", 20)) <= 0
            or getattr(self.world, "_pending_player_respawn", None) is not None):
            destroy(entity)
            return False
        if not self.inventory.remove("arrow", 1):
            destroy(entity)
            return False
        wear = self.inventory.damage_slot(slot, 1, expected=stack)
        if not wear.changed:
            self.inventory.add("arrow", 1)
            destroy(entity)
            return False
        dimension, revision = self._pearl_world_token()
        arrow = PlayerArrowProjectile(
            entity=entity, dimension=dimension, dimension_revision=revision,
            velocity=tuple(component * 60.0 * power for component in direction),
            damage=max(1, int(math.ceil(6.0 * power))),
        )
        arrows = getattr(self, "_player_arrows", None)
        if arrows is None:
            arrows = []
            self._player_arrows = arrows
        arrows.append(arrow)
        self._sync_inventory_ui()
        self._begin_viewmodel_action("use")
        self._play_effect("skeleton.attack", origin)
        if wear.broke:
            self._play_effect("item.break", origin)
            self.ui.show_status("Your bow broke", 1.0)
        self._cooldown_remaining = ACTION_COOLDOWN
        return True

    def _update_player_arrows(self, dt: float) -> None:
        arrows = tuple(getattr(self, "_player_arrows", ()))
        if not arrows:
            return
        if (int(getattr(self.ui, "health", 20)) <= 0
            or getattr(self.world, "_pending_player_respawn", None) is not None):
            self.clear_ender_pearls()
            return
        from player_projectiles import step_arrow
        from end_crystal_targeting import crystal_positions, raycast_end_crystals

        # Discover loaded crystals once for this update, then reuse that small
        # candidate set for every swept segment. Each hit rechecks the block.
        crystals = crystal_positions(self.world)
        def crystal_raycast(origin, direction, distance):
            return raycast_end_crystals(
                self.world, origin, direction, distance, positions=crystals,
            )

        epoch = int(getattr(self, "_player_projectile_epoch", 0))
        token = self._pearl_world_token()
        retained = []
        for index, arrow in enumerate(arrows):
            if (arrow.dimension, arrow.dimension_revision) != token:
                destroy(arrow.entity)
                continue
            if not bool(getattr(self.player, "movement_ready", False)):
                retained.append(arrow)
                continue
            impact = step_arrow(
                arrow, dt, self._arrow_collision_block,
                mob_raycast=getattr(getattr(self, "mobs", None), "raycast", None),
                object_raycast=crystal_raycast,
            )
            if impact is None:
                retained.append(arrow)
                continue
            destroy(arrow.entity)
            if impact.block_hit is not None and self.world.get_block(*impact.block_hit.voxel) == 135:
                self._destroy_end_crystal(impact.block_hit.voxel)
            if impact.mob_hit is not None:
                damage = getattr(getattr(self, "mobs", None), "damage", None)
                if callable(damage):
                    species = getattr(getattr(getattr(impact.mob_hit, "state", None), "blueprint", None), "key", "")
                    if species in ("shulker", "ender_dragon", "dragon"):
                        damage(impact.mob_hit, amount=arrow.damage, projectile=True)
                    else:
                        damage(impact.mob_hit, amount=arrow.damage)
            if (int(getattr(self, "_player_projectile_epoch", 0)) != epoch
                or self._pearl_world_token() != token
                or int(getattr(self.ui, "health", 20)) <= 0
                or getattr(self.world, "_pending_player_respawn", None) is not None):
                # Damage/drop callbacks can synchronously end this lifecycle.
                # Never restore its retained list after the cleanup hook ran.
                if int(getattr(self, "_player_projectile_epoch", 0)) == epoch:
                    for pending in (*retained, *arrows[index + 1:]):
                        destroy(pending.entity)
                    self._player_arrows = []
                return
        self._player_arrows = retained

    def _pearl_world_token(self) -> tuple[str, int]:
        """Identify one exact streamed dimension incarnation."""

        try:
            revision = int(getattr(self.world, "dimension_revision", 0))
        except (TypeError, ValueError):
            revision = 0
        return str(getattr(self.world, "dimension", "")), revision

    def _pearl_cell_is_loaded(self, x: int, z: int) -> bool:
        """Reject the AIR placeholder returned for an ungenerated chunk."""

        checker = getattr(self.world, "_fluid_cell_loaded", None)
        if callable(checker):
            try:
                return bool(checker(int(x), int(z)))
            except Exception:
                return False
        chunks = getattr(self.world, "chunks", None)
        if isinstance(chunks, dict):
            return world_to_chunk(int(x), int(z)) in chunks
        # Focused test worlds and compatible third-party worlds may expose only
        # get_block(); those implementations do not use streamed AIR sentinels.
        return True

    def _pearl_collision_block(self, x: int, y: int, z: int) -> int:
        """Return a conservative collision value for one projectile query."""

        if not self._pearl_cell_is_loaded(x, z):
            return MISSING_BLOCK

        getter = getattr(self.world, "get_block", None)
        if not callable(getter):
            return AIR
        try:
            return int(getter(x, y, z))
        except Exception:
            return MISSING_BLOCK

    def _arrow_collision_block(self, x: int, y: int, z: int) -> int:
        value = self._pearl_collision_block(x, y, z)
        # End crystals are targetable entities visually; the block registry
        # correctly leaves them nonsolid for movement. Arrows still hit them.
        return OBSIDIAN if value == 135 else value

    def _pearl_roof_launch_target(
        self,
        origin: tuple[float, float, float],
        direction: tuple[float, float, float],
        initial_hit: RaycastHit | None,
    ) -> tuple[int, int, int] | None:
        """Record the narrow ladder/upper-bedrock setup at throw time."""

        roof_y = LEGACY_TERRAIN_HEIGHT - 1
        if (
            self._pearl_world_token()[0] != "nether"
            or initial_hit is None
            or initial_hit.voxel[1] != roof_y
            or initial_hit.block_id != block_catalog.BEDROCK
            or initial_hit.normal != (0, -1, 0)
            or direction[1] < 0.75
        ):
            return None
        player = getattr(self, "player", None)
        ladder_contact = getattr(player, "_touches_ladder", None)
        if not callable(ladder_contact) or not ladder_contact():
            return None
        position = (float(player.x), float(player.y), float(player.z))
        height = max(0.1, float(getattr(player, "height", 1.8)))
        width = max(0.1, float(getattr(player, "width", 0.62)))
        head_gap = roof_y - (position[1] + height)
        if (
            not -1e-4 <= head_gap <= 0.06
            or not position[1] <= origin[1] < roof_y
            or abs(origin[0] - position[0]) > width * 0.5
            or abs(origin[2] - position[2]) > width * 0.5
            or not self._pearl_player_position_is_clear(position)
        ):
            return None
        return initial_hit.voxel

    def _try_throw_ender_pearl(self) -> bool:
        """Launch the selected pearl into the existing world collision model."""

        if self.selected_item_key != "ender_pearl":
            return False
        if float(getattr(self, "_ender_pearl_cooldown", 0.0)) > 1e-6:
            self.ui.show_status("The ender pearl is still cooling down", 0.55)
            return False
        try:
            origin_value = camera.world_position
            direction_value = camera.forward
            origin = (
                float(origin_value.x), float(origin_value.y), float(origin_value.z)
            )
            direction = (
                float(direction_value.x),
                float(direction_value.y),
                float(direction_value.z),
            )
            length = math.sqrt(sum(component * component for component in direction))
            if length <= 1e-9 or not all(
                math.isfinite(component) for component in (*origin, *direction)
            ):
                return False
            direction = tuple(component / length for component in direction)
            desired_launch = tuple(
                origin[index] + direction[index] * 0.42 for index in range(3)
            )
            initial_hit = voxel_dda(
                origin,
                direction,
                0.42,
                self._pearl_collision_block,
                lambda block_id: is_solid_block(block_id),
            )
            nether_roof_target = self._pearl_roof_launch_target(
                origin, direction, initial_hit
            )
            if initial_hit is None:
                launch = desired_launch
            else:
                launch_distance = max(0.0, float(initial_hit.distance) - 0.015)
                launch = tuple(
                    origin[index] + direction[index] * launch_distance
                    for index in range(3)
                )
            entity = Entity(
                name="thrown_ender_pearl",
                model="sphere",
                texture=self._item_texture("ender_pearl"),
                collider=None,
                position=Vec3(*launch),
                scale=(0.18, 0.18, 0.18),
                color=color.rgba32(255, 255, 255, 255),
            )
            from item_visuals import configure_item_shader
            configure_item_shader(
                entity, entity.texture,
                brightness=float(getattr(self.world, "world_brightness", 1.0)),
            )
        except Exception:
            return False
        if not self._remove_held_item("ender_pearl"):
            destroy(entity)
            return False
        velocity = tuple(component * 28.0 for component in direction)
        dimension, dimension_revision = self._pearl_world_token()
        pearls = getattr(self, "_ender_pearls", None)
        if pearls is None:
            pearls = []
            self._ender_pearls = pearls
        pearls.append(
            EnderPearlProjectile(
                entity=entity,
                dimension=dimension,
                velocity=velocity,
                # The camera is attached at eye height inside the already
                # collision-safe player AABB.  The visual launch point can be
                # clamped against an adjacent wall, so it is not necessarily a
                # valid whole-player fallback.
                last_clear_position=origin,
                dimension_revision=dimension_revision,
                nether_roof_target=nether_roof_target,
            )
        )
        self._ender_pearl_cooldown = 1.0
        self._sync_inventory_ui()
        self._play_effect("ender_pearl.throw", launch)
        self.ui.show_status("Ender pearl thrown", 0.65)
        return True

    def _pearl_player_position_is_clear(
        self,
        position: Sequence[float],
    ) -> bool:
        """Validate the complete player AABB without requiring a floor."""

        try:
            center_x, feet_y, center_z = map(float, position)
            width = max(0.1, float(getattr(self.player, "width", 0.62)))
            height = max(0.1, float(getattr(self.player, "height", 1.8)))
        except (TypeError, ValueError):
            return False
        if not all(math.isfinite(value) for value in (center_x, feet_y, center_z)):
            return False
        if feet_y < 0.001:
            return False
        half = width * 0.5
        epsilon = 1e-5
        min_x = math.floor(center_x - half + epsilon)
        max_x = math.floor(center_x + half - epsilon)
        min_y = math.floor(feet_y + epsilon)
        max_y = math.floor(feet_y + height - epsilon)
        min_z = math.floor(center_z - half + epsilon)
        max_z = math.floor(center_z + half - epsilon)
        for block_x in range(min_x, max_x + 1):
            for block_y in range(min_y, max_y + 1):
                for block_z in range(min_z, max_z + 1):
                    if not self._pearl_cell_is_loaded(block_x, block_z):
                        return False
                    block_id = int(self.world.get_block(block_x, block_y, block_z))
                    if is_solid_block(block_id) or block_id in (LAVA, NETHER_PORTAL):
                        return False
        return True

    def _pearl_arrival_position(
        self,
        pearl: EnderPearlProjectile,
        hit: RaycastHit | None,
        impact: tuple[float, float, float],
    ) -> tuple[float, float, float] | None:
        """Choose the nearest player-sized clear location around one impact."""

        roof_arrival = self._pearl_roof_arrival_position(pearl, hit, impact)
        if roof_arrival is not None:
            return roof_arrival
        eye_height = max(0.1, float(getattr(self.player, "eye_height", 1.62)))
        height = max(0.1, float(getattr(self.player, "height", 1.8)))
        half = max(0.1, float(getattr(self.player, "width", 0.62))) * 0.5
        if hit is None:
            primary = (impact[0], impact[1] - eye_height, impact[2])
            candidates: list[tuple[float, float, float]] = [primary]
        else:
            normal_x, normal_y, normal_z = hit.normal
            if normal_y > 0:
                primary_y = float(hit.voxel[1]) + 1.001
            elif normal_y < 0:
                primary_y = float(hit.voxel[1]) - height - 0.001
            else:
                primary_y = impact[1] - eye_height
            primary = (
                impact[0] + normal_x * (half + 0.055),
                primary_y,
                impact[2] + normal_z * (half + 0.055),
            )
            candidates = [primary]
            if hit.previous is not None:
                previous_x, previous_y, previous_z = hit.previous
                candidates.extend((
                    (previous_x + 0.5, primary_y, previous_z + 0.5),
                    (previous_x + 0.5, previous_y + 0.001, previous_z + 0.5),
                    (previous_x + 0.5, previous_y - 0.999, previous_z + 0.5),
                ))
        last_x, last_y, last_z = pearl.last_clear_position
        candidates.append((last_x, last_y - eye_height, last_z))
        for candidate in candidates:
            if self._pearl_player_position_is_clear(candidate):
                return candidate
        return None

    def _pearl_roof_arrival_position(
        self,
        pearl: EnderPearlProjectile,
        hit: RaycastHit | None,
        impact: tuple[float, float, float],
    ) -> tuple[float, float, float] | None:
        """Reproduce the roof clip without bypassing other wall collisions."""

        target = pearl.nether_roof_target
        roof_y = LEGACY_TERRAIN_HEIGHT - 1
        if (
            target is None
            or pearl.dimension != "nether"
            or self._pearl_world_token() != (pearl.dimension, pearl.dimension_revision)
            or hit is None
            or hit.voxel != target
            or target[1] != roof_y
            or hit.normal != (0, -1, 0)
            or hit.block_id != block_catalog.BEDROCK
            or not 0.0 <= pearl.age <= 0.25
            or not math.isfinite(pearl.velocity[1])
            or pearl.velocity[1] <= 0.0
            or not roof_y - 0.10 <= impact[1] <= roof_y
            or self._pearl_collision_block(*target) != block_catalog.BEDROCK
        ):
            return None
        half = max(0.1, float(getattr(self.player, "width", 0.62))) * 0.5
        epsilon = 1e-5
        for candidate in (
            (impact[0], float(LEGACY_TERRAIN_HEIGHT) + 0.001, impact[2]),
            (target[0] + 0.5, float(LEGACY_TERRAIN_HEIGHT) + 0.001, target[2] + 0.5),
        ):
            if not self._pearl_player_position_is_clear(candidate):
                continue
            # The entire foot-print must land on the loaded top bedrock.
            # This also rejects a roof hole or an unloaded neighboring chunk.
            if all(
                self._pearl_collision_block(x, roof_y, z) == block_catalog.BEDROCK
                for x in range(
                    math.floor(candidate[0] - half + epsilon),
                    math.floor(candidate[0] + half - epsilon) + 1,
                )
                for z in range(
                    math.floor(candidate[2] - half + epsilon),
                    math.floor(candidate[2] + half - epsilon) + 1,
                )
            ):
                return candidate
        return None

    def _finish_ender_pearl(
        self,
        pearl: EnderPearlProjectile,
        hit: RaycastHit | None,
        impact: tuple[float, float, float],
    ) -> bool:
        """Retire one projectile and report whether its owner lifecycle changed."""

        destroy(pearl.entity)
        arrival = self._pearl_arrival_position(pearl, hit, impact)
        if arrival is None:
            self.ui.show_status("The pearl found no safe landing spot", 1.0)
            return False
        try:
            self.player.position = Vec3(*arrival)
        except Exception:
            self.player.x, self.player.y, self.player.z = arrival
        self.player.vertical_velocity = 0.0
        self.player.grounded = False
        if hasattr(self.player, "fall_distance"):
            self.player.fall_distance = 0.0
        if hasattr(self.player, "_fall_cushioned"):
            self.player._fall_cushioned = False
        self._play_effect("enderman.teleport", arrival)
        token_before_damage = self._pearl_world_token()
        try:
            health_before = int(getattr(self.ui, "health"))
        except (AttributeError, TypeError, ValueError):
            health_before = None
        damage_dealt: object = None
        taker = getattr(self.ui, "take_damage", None)
        if callable(taker):
            damage_dealt = taker(5, source="Ender pearl", bypass_armor=True)
        try:
            applied_damage = max(0, int(math.ceil(float(damage_dealt))))
        except (TypeError, ValueError):
            applied_damage = 5 if callable(taker) else 0
        fatal = bool(
            health_before is not None
            and health_before > 0
            and applied_damage >= health_before
        )
        lifecycle_changed = bool(
            fatal
            or self._pearl_world_token() != token_before_damage
            or getattr(self.world, "_pending_player_respawn", None) is not None
            or not bool(getattr(self.player, "movement_ready", True))
        )
        if not lifecycle_changed:
            self.ui.show_status("Teleported with an ender pearl · -5 HP", 1.1)
        self._force_raycast = True
        return lifecycle_changed

    def _update_ender_pearls(self, dt: float) -> None:
        """Advance fast pearls with swept voxel collisions and bounded steps."""

        pearls = tuple(getattr(self, "_ender_pearls", ()))
        if not pearls:
            return

        def retire_many(projectiles: Sequence[EnderPearlProjectile]) -> None:
            for projectile in projectiles:
                destroy(projectile.entity)

        current_token = self._pearl_world_token()
        if getattr(self.world, "_pending_player_respawn", None) is not None:
            retire_many(pearls)
            self._ender_pearls = []
            return
        if not bool(getattr(self.player, "movement_ready", True)):
            # Ordinary chunk streaming pauses matching pearls. Dimension swaps
            # still retire their old-world projectiles immediately.
            paused: list[EnderPearlProjectile] = []
            for pearl in pearls:
                pearl_token = (pearl.dimension, int(pearl.dimension_revision))
                if pearl_token == current_token:
                    paused.append(pearl)
                else:
                    destroy(pearl.entity)
            self._ender_pearls = paused
            return

        retained: list[EnderPearlProjectile] = []
        for pearl_index, pearl in enumerate(pearls):
            pearl_token = (pearl.dimension, int(pearl.dimension_revision))
            if pearl_token != self._pearl_world_token():
                destroy(pearl.entity)
                continue
            remaining = max(0.0, float(dt))
            resolved = False
            while remaining > 1e-8 and not resolved:
                step_dt = min(0.02, remaining)
                remaining -= step_dt
                pearl.age += step_dt
                if pearl.age >= 8.0:
                    destroy(pearl.entity)
                    resolved = True
                    break
                try:
                    position = (
                        float(pearl.entity.x),
                        float(pearl.entity.y),
                        float(pearl.entity.z),
                    )
                except Exception:
                    destroy(pearl.entity)
                    resolved = True
                    break
                vx, vy, vz = pearl.velocity
                displacement = (vx * step_dt, vy * step_dt, vz * step_dt)
                distance = math.sqrt(sum(component * component for component in displacement))
                block_hit = None
                mob_hit_distance = math.inf
                if distance > 1e-9:
                    block_hit = voxel_dda(
                        position,
                        displacement,
                        distance,
                        self._pearl_collision_block,
                        lambda block_id: is_solid_block(block_id) or block_id == 130,
                    )
                    mob_raycast = getattr(getattr(self, "mobs", None), "raycast", None)
                    if callable(mob_raycast):
                        try:
                            mob_hit = mob_raycast(position, displacement, distance)
                            candidate_distance = float(getattr(mob_hit, "distance"))
                            if (
                                math.isfinite(candidate_distance)
                                and -1e-6 <= candidate_distance <= distance + 1e-6
                            ):
                                mob_hit_distance = max(0.0, candidate_distance)
                        except Exception:
                            mob_hit_distance = math.inf

                block_hit_distance = (
                    math.inf if block_hit is None else max(0.0, float(block_hit.distance))
                )
                # A block wins an exact tie so an entity touching the far side
                # cannot pull a pearl through the wall shielding it.
                hit = block_hit
                impact_distance = block_hit_distance
                if mob_hit_distance < block_hit_distance - 1e-6:
                    hit = None
                    impact_distance = mob_hit_distance
                if math.isfinite(impact_distance):
                    if hit is not None and hit.block_id == 130:
                        gateway = getattr(self.world, "travel_end_gateway_from", None)
                        if callable(gateway) and gateway(tuple(value + .5 for value in hit.voxel)):
                            destroy(pearl.entity)
                            retire_many(retained)
                            retire_many(pearls[pearl_index + 1:])
                            self._ender_pearls = []
                            return
                    if self._pearl_world_token() != pearl_token:
                        destroy(pearl.entity)
                        retire_many(retained)
                        retire_many(pearls[pearl_index + 1:])
                        self._ender_pearls = []
                        return
                    unit = tuple(component / distance for component in displacement)
                    arrival_distance = max(0.0, impact_distance - 0.015)
                    impact = tuple(
                        position[index] + unit[index] * arrival_distance
                        for index in range(3)
                    )
                    lifecycle_changed = self._finish_ender_pearl(pearl, hit, impact)
                    resolved = True
                    if (
                        lifecycle_changed
                        or self._pearl_world_token() != pearl_token
                        or getattr(self.world, "_pending_player_respawn", None) is not None
                        or not bool(getattr(self.player, "movement_ready", True))
                    ):
                        retire_many(retained)
                        retire_many(pearls[pearl_index + 1:])
                        self._ender_pearls = []
                        return
                    break
                next_position = tuple(
                    position[index] + displacement[index] for index in range(3)
                )
                eye_height = max(
                    0.1, float(getattr(self.player, "eye_height", 1.62))
                )
                if self._pearl_player_position_is_clear((
                    next_position[0],
                    next_position[1] - eye_height,
                    next_position[2],
                )):
                    pearl.last_clear_position = next_position
                pearl.entity.position = Vec3(*next_position)
                drag = math.pow(0.99, step_dt * 20.0)
                pearl.velocity = (vx * drag, (vy - 12.0 * step_dt) * drag, vz * drag)
                try:
                    pearl.entity.rotation_x = (
                        float(pearl.entity.rotation_x) + 540.0 * step_dt
                    ) % 360.0
                    pearl.entity.rotation_y = (
                        float(pearl.entity.rotation_y) + 360.0 * step_dt
                    ) % 360.0
                except Exception:
                    pass
            if not resolved:
                retained.append(pearl)
        self._ender_pearls = retained

    def _cycle_recipe(self, delta: int) -> None:
        indices = tuple(
            index for index, recipe in enumerate(CRAFTING_RECIPES)
            if not self._furnace_mode or recipe.requires_furnace
        )
        if not indices:
            return
        try:
            current = indices.index(self._recipe_index)
        except ValueError:
            current = -1 if int(delta) >= 0 else 0
        self._recipe_index = indices[(current + int(delta)) % len(indices)]
        self._refresh_recipe_ui()

    def _craft_selected_recipe(self) -> bool:
        self._validate_open_station_context()
        taker = getattr(self.ui, "take_crafting_output", None)
        output = getattr(self.ui, "validated_crafting_output", None)
        before = tuple(getattr(self.ui, "crafting_grid", ()))
        output_before = output
        if not callable(taker) or output is None or not before:
            self.ui.show_status("The grid does not match a recipe", 0.9)
            self._refresh_recipe_ui()
            return False
        taker()
        if (tuple(getattr(self.ui, "crafting_grid", ())) == before
                and getattr(self.ui, "validated_crafting_output", None) == output_before):
            self.ui.show_status("There is no room for the crafted item", 0.9)
            self._refresh_recipe_ui()
            return False
        self._sync_inventory_ui()
        self.ui.show_status(f"Crafted {output.display_name} ×{output.count}", 1.1)
        return True

    def _open_crafting_table(self) -> bool:
        if self.current_hit is None:
            return False
        self._chest_mode = False
        self._chest_station = None
        self._inventory_open = True
        self._crafting_table_mode = True
        self._furnace_mode = False
        self._crafting_table_station = (
            self.world.dimension,
            *self.current_hit.voxel,
        )
        self._furnace_station = None
        presenter = getattr(self.ui, "show_inventory", None)
        if callable(presenter):
            presenter(True, crafting_table=True, furnace=False)
        locker = getattr(self.player, "set_mouse_locked", None)
        if callable(locker):
            locker(False)
        self._refresh_recipe_ui()
        return True

    def _open_furnace(self) -> bool:
        if self.current_hit is None:
            return False
        key = (self.world.dimension, *self.current_hit.voxel)
        if not self._station_is_available(key, FURNACE):
            return False
        try:
            furnace = self._station_store().get_or_create_furnace(key)
        except ValueError as exc:
            self.ui.show_status(f"Furnace unavailable: {exc}", 1.5)
            return False
        self._chest_mode = False
        self._chest_station = None
        self._inventory_open = True
        self._crafting_table_mode = False
        self._furnace_mode = True
        self._crafting_table_station = None
        self._furnace_station = key
        smelts = tuple(
            index for index, recipe in enumerate(CRAFTING_RECIPES)
            if recipe.requires_furnace
        )
        if smelts:
            has_item = getattr(getattr(self, "inventory", None), "has", lambda _item: False)
            # Prefer a material the player carries, even when coal is missing;
            # that keeps the visible recipe useful while fuel is being added.
            self._recipe_index = next((
                index for index in smelts
                if any(
                    item != "coal" and has_item(item)
                    for ingredient in CRAFTING_RECIPES[index].ingredients
                    for item in ingredient.items
                )
            ), smelts[0])
        presenter = getattr(self.ui, "show_inventory", None)
        if callable(presenter):
            presenter(True, crafting_table=False, furnace=True, furnace_state=furnace)
        locker = getattr(self.player, "set_mouse_locked", None)
        if callable(locker):
            locker(False)
        self._refresh_recipe_ui()
        return True

    def _eat_food(self) -> bool:
        """Eat selected food first, then fall back to the best carried food."""

        if self.selected_item_key == "chorus_fruit":
            # Chorus remains usable at full HP, like milk, because its primary
            # effect does not depend on gaining health.
            return self._eat_chorus_fruit(selected=True)
        if self.selected_item_key == "milk_bucket":
            # Milk is a drink rather than HP food. Keep its container in the
            # same physical slot, even at full health or with a full inventory.
            self.inventory.set_slot(self.inventory.selected_hotbar_slot, ItemStack("empty_bucket"))
            clear_effects = getattr(self.player, "clear_status_effects", None)
            if callable(clear_effects):
                clear_effects()
            self._sync_inventory_ui()
            self._begin_viewmodel_action("use")
            self.ui.show_status("Drank the milk. Bucket emptied.", 1.0)
            return True
        if getattr(self.ui, "health", 0) >= getattr(self.ui, "max_health", 20):
            self.ui.show_status("You are already at full health", 0.9)
            return False
        selected = self.selected_item_key
        selected_definition = ITEM_DEFINITIONS.get(selected)
        eat_selected = selected_definition is not None and selected_definition.food_healing > 0
        food = selected if eat_selected else self.inventory.best_food()
        if food is None:
            self.ui.show_status("No food in your inventory", 0.9)
            return False
        if food == "chorus_fruit":
            return self._eat_chorus_fruit(selected=False)
        healing = ITEM_DEFINITIONS[food].food_healing
        healed = self.ui.heal(healing)
        if healed <= 0:
            return False
        if eat_selected:
            # Consume the actual held stack even if another stack of the same
            # food appears earlier in the inventory's spatial slot order.
            self.inventory.extract_slot(self.inventory.selected_hotbar_slot, 1)
        else:
            self.inventory.remove(food)
        self._sync_inventory_ui()
        self.ui.show_status(f"Ate {item_display_name(food)} · +{healed} HP", 1.0)
        return True

    def _chorus_position_occupied(self, position: Sequence[float]) -> bool:
        """Keep fruit arrivals outside live mobs' actual gameplay bounds."""

        manager = getattr(self, "mobs", None)
        half = float(getattr(self.player, "width", 0.62)) * 0.5
        height = float(getattr(self.player, "height", 1.8))
        x, y, z = map(float, position)
        for state in getattr(manager, "mobs", ()):
            entity = getattr(state, "entity", None)
            if (
                entity is None or not bool(getattr(entity, "enabled", False))
                or float(getattr(state, "health", 0.0)) <= 0.0
                or bool(getattr(state, "death_started", False))
                or getattr(state, "pending_dimension", None) is not None
                or str(getattr(state, "resident_dimension", self.world.dimension)) != str(self.world.dimension)
            ):
                continue
            extents = getattr(manager, "_mob_horizontal_half_extents", None)
            height_getter = getattr(manager, "_mob_collision_height", None)
            if callable(extents):
                half_x, half_z = extents(state)
            else:
                half_x = half_z = float(getattr(entity, "width", 0.6)) * 0.5
            mob_height = height_getter(state) if callable(height_getter) else float(getattr(entity, "height", 1.8))
            if (
                x - half < float(entity.x) + half_x and x + half > float(entity.x) - half_x
                and z - half < float(entity.z) + half_z and z + half > float(entity.z) - half_z
                and y < float(entity.y) + mob_height and y + height > float(entity.y)
            ):
                return True
        return False

    def _chorus_arrival_position(self) -> tuple[float, float, float] | None:
        rng = getattr(self, "_chorus_rng", None)
        if rng is None:
            self._chorus_rng = rng = random.Random()
        return find_chorus_destination(
            (self.player.x, self.player.y, self.player.z),
            self.world.get_block, self._pearl_cell_is_loaded,
            rng=rng, width=float(getattr(self.player, "width", 0.62)),
            height=float(getattr(self.player, "height", 1.8)),
            world_height=CHUNK_HEIGHT, occupied=self._chorus_position_occupied,
        )

    def _eat_chorus_fruit(self, *, selected: bool) -> bool:
        """Consume once, then attempt the loaded-ground Chorus teleport."""

        if (
            float(getattr(self, "_chorus_fruit_cooldown", 0.0)) > 1e-6
        ):
            self.ui.show_status("The chorus fruit is still cooling down", 0.6)
            return False
        if (
            not bool(getattr(self.player, "movement_ready", True))
            or int(getattr(self.ui, "health", 20)) <= 0
            or getattr(self.world, "_pending_player_respawn", None) is not None
        ):
            return False
        if selected:
            if self.selected_item_key != "chorus_fruit":
                return False
            consumed = self.inventory.extract_slot(self.inventory.selected_hotbar_slot, 1)
        else:
            consumed = self.inventory.remove("chorus_fruit")
        if not consumed:
            return False
        self._chorus_fruit_cooldown = CHORUS_FRUIT_COOLDOWN
        healed = self.ui.heal(ITEM_DEFINITIONS["chorus_fruit"].food_healing)
        origin = (float(self.player.x), float(self.player.y), float(self.player.z))
        arrival = self._chorus_arrival_position()
        self._play_effect("chorus_fruit.eat", origin)
        self._cancel_bow_draw()
        self._cancel_mining()
        if arrival is not None:
            self.player.position = Vec3(*arrival)
            self.player.vertical_velocity = 0.0
            self.player.grounded = True
            self.player.fall_distance = 0.0
            self.player._fall_cushioned = False
            stop_gliding = getattr(self.player, "stop_gliding", None)
            if callable(stop_gliding):
                stop_gliding()
            self._play_effect("chorus_fruit.teleport", arrival)
            self._force_raycast = True
        self._sync_inventory_ui()
        self._begin_viewmodel_action("use")
        effect = "teleported" if arrival is not None else "no safe landing spot"
        health = f" · +{healed} HP" if healed > 0 else ""
        self.ui.show_status(f"Ate chorus fruit · {effect}{health}", 1.1)
        return True

    def _try_milk_cow(self) -> bool:
        """Fill the actual held bucket from a nearby live, visible cow."""

        held = self.selected_item_stack
        if held is None or held.item != "empty_bucket":
            return False
        hit = getattr(self, "current_mob_hit", None)
        if hit is None:
            return False
        if not self._mob_is_primary_target() or float(hit.distance) > BLOCK_REACH:
            return False
        state = hit.state
        entity = getattr(state, "entity", None)
        if (
            getattr(getattr(state, "blueprint", None), "key", None) != "cow"
            or entity is None
            or not bool(getattr(entity, "enabled", False))
            or float(getattr(state, "health", 0)) <= 0
            or bool(getattr(state, "death_started", False))
            or getattr(state, "pending_dimension", None) is not None
            or str(getattr(state, "resident_dimension", self.world.dimension)) != str(self.world.dimension)
        ):
            return False
        manager_states = getattr(getattr(self, "mobs", None), "mobs", None)
        if manager_states is not None and not any(candidate is state for candidate in manager_states):
            return False
        # Raycasts are cached briefly. Recheck the cow's current position so a
        # recycled or moved body cannot be milked from its previous location.
        distance_sq = sum(
            (float(getattr(entity, axis, 0.0)) - float(getattr(self.player, axis, 0.0))) ** 2
            for axis in ("x", "y", "z")
        )
        if distance_sq > (BLOCK_REACH + 1.0) ** 2:
            return False
        slot = int(self.inventory.selected_hotbar_slot)
        if held.count == 1:
            self.inventory.set_slot(slot, ItemStack("milk_bucket"))
        else:
            # With a stack of empties the filled bucket needs another slot.
            # Insert first: refusal leaves every inventory cell untouched.
            if self.inventory.insert(ItemStack("milk_bucket"), allow_partial=False) is not None:
                self.ui.show_status("No room for a milk bucket", 1.0)
                return False
            self.inventory.extract_slot(slot, 1)
        self._sync_inventory_ui()
        self.ui.show_status("Milked the cow and filled your bucket", 1.0)
        self._force_raycast = True
        return True

    def _try_fill_bucket(self) -> bool:
        legacy_selection = self.selected_index != int(
            getattr(self.inventory, "selected_hotbar_slot", 0)
        )
        held_item = self.selected_item_key
        if not legacy_selection and held_item != "empty_bucket":
            return False
        selected_fluid = self.selected_block_id
        # Legacy catalogue controls selected the fluid type.  The spatial
        # inventory's empty bucket instead accepts whichever source is hit.
        if legacy_selection and selected_fluid not in (WATER, LAVA):
            return False
        pickup_modifier = bool(held_keys["shift"] or held_keys["left shift"])
        if legacy_selection and (
            self.inventory.has(placement_item_key(selected_fluid))
            and not pickup_modifier
        ):
            return False
        hit = getattr(self, "current_liquid_hit", None) or self.current_hit
        if hit is None or hit.block_id not in (WATER, LAVA):
            return False
        if legacy_selection and hit.block_id != selected_fluid:
            return False
        if not self.inventory.has("empty_bucket"):
            return False
        remover = getattr(self.world, "remove_fluid_source", None)
        changed = (
            bool(remover(*hit.voxel, hit.block_id))
            if callable(remover)
            else bool(self.world.set_block(*hit.voxel, AIR, 0))
        )
        if not changed:
            self.ui.show_status("Fill the bucket from a water or lava source", 1.1)
            return False
        self._remove_held_item("empty_bucket")
        filled = "water_bucket" if hit.block_id == WATER else "lava_bucket"
        remainder = self.inventory.insert(ItemStack(filled))
        if remainder is not None:
            # Capacity can only change through an external UI callback between
            # source removal and commit. Restore the source rather than lose it.
            restorer = getattr(self.world, "place_fluid_source", None)
            if callable(restorer):
                restorer(*hit.voxel, hit.block_id)
            self.inventory.add("empty_bucket")
            self.ui.show_status("No room for the filled bucket", 0.9)
            return False
        self._sync_inventory_ui()
        self.ui.show_status(f"Filled {item_display_name(filled)}", 0.9)
        self._force_raycast = True
        return True

    def _remove_held_item(self, item: str, count: int = 1) -> bool:
        selected = self.selected_item_stack
        amount = max(1, int(count))
        if selected is not None and selected.item == str(item) and selected.count >= amount:
            extracted = self.inventory.extract_slot(
                int(self.inventory.selected_hotbar_slot), amount
            )
            return extracted is not None
        return self.inventory.remove(str(item), amount)

    def _villager_profile_for(self, state: object) -> object | None:
        if not callable(assign_villager_profile):
            return None
        # The mob layer owns the visible profession, skin, and conversation
        # identity.  Trading must resolve that same profile instead of
        # independently assigning a second resident at identical coordinates.
        resolver = getattr(self.mobs, "villager_profile", None)
        if callable(resolver):
            direct = resolver(state)
            if direct is not None:
                return direct
        direct = getattr(state, "villager_data", None)
        if direct is None:
            direct = getattr(state, "villager_profile", None)
        if direct is not None:
            return direct
        home_value = getattr(state, "home", None)
        entity = getattr(state, "entity", None)
        if home_value is None:
            home = (
                round(float(getattr(entity, "x", 0.0))),
                round(float(getattr(entity, "z", 0.0))),
            )
        else:
            home = (round(float(home_value[0])), round(float(home_value[1])))
        spawn_slot = max(0, int(getattr(state, "spawn_slot", 0)))
        cache_key = (str(self.world.dimension), home[0], home[1], spawn_slot)
        profile = self._villager_profiles.get(cache_key)
        if profile is None:
            resident_index = 0
            if self.mobs is not None:
                peers = sorted(
                    (
                        candidate
                        for candidate in getattr(self.mobs, "mobs", ())
                        if getattr(getattr(candidate, "blueprint", None), "key", "")
                        == "villager"
                        and int(getattr(candidate, "spawn_slot", 0)) <= spawn_slot
                        and (
                            getattr(candidate, "home", None) is not None
                            and (
                                round(float(candidate.home[0])),
                                round(float(candidate.home[1])),
                            )
                            == home
                        )
                    ),
                    key=lambda candidate: int(getattr(candidate, "spawn_slot", 0)),
                )
                resident_index = max(0, len(peers) - 1)
            profile = assign_villager_profile(
                int(getattr(getattr(self.world, "generator", None), "seed", WORLD_SEED)),
                self.world.dimension,
                home,
                resident_index,
            )
            self._villager_profiles[cache_key] = profile
        return profile

    def _trade_ledger_for(self, profile: object) -> object | None:
        if TradeLedger is None:
            return None
        villager_id = str(getattr(profile, "villager_id", ""))
        ledger = self._trade_ledgers.get(villager_id)
        if ledger is not None:
            return ledger
        profession = getattr(profile, "profession", None)
        profession_key = str(getattr(profession, "key", ""))
        stored_trades = self._villager_state.get("trades", {})
        record = (
            stored_trades.get(villager_id, {})
            if isinstance(stored_trades, dict)
            else {}
        )
        uses = record.get("uses", {}) if isinstance(record, dict) else {}
        try:
            ledger = TradeLedger(
                profession_key,
                dict(uses) if isinstance(uses, dict) else {},
            )
        except (TypeError, ValueError):
            ledger = TradeLedger(profession_key)
        self._trade_ledgers[villager_id] = ledger
        return ledger

    def _try_open_villager_trade(self) -> bool:
        if not self._mob_is_primary_target() or self.current_mob_hit is None:
            return False
        state = self.current_mob_hit.state
        if getattr(state.blueprint, "key", "") != "villager":
            return False
        profile = self._villager_profile_for(state)
        if profile is None:
            return False
        ledger = self._trade_ledger_for(profile)
        if ledger is None:
            return False
        profession = getattr(profile, "profession")
        self._active_trade = (profile, ledger)
        self._active_trade_source = state
        self._active_trade_context = (
            int(getattr(state, "generation", 0)),
            str(self.world.dimension),
            int(getattr(self.player, "respawn_revision", 0)),
            str(getattr(profile, "villager_id", "")),
        )
        self._inventory_open = True
        if not self._active_trade_is_available():
            self._active_trade = None
            self._active_trade_source = None
            self._active_trade_context = None
            self._inventory_open = False
            return False
        self._crafting_table_mode = False
        self._furnace_mode = False
        self._crafting_table_station = None
        self._furnace_station = None
        self._cancel_mining()
        self._cancel_bow_draw()
        locker = getattr(self.player, "set_mouse_locked", None)
        if callable(locker):
            locker(False)
        self._refresh_villager_trade_prices(force=True)
        self.ui.show_status(
            f"{profession.display_name}: Choose a trade",
            1.0,
        )
        return True

    def _villager_price_level(self) -> int:
        active = getattr(self, "_active_trade", None)
        getter = getattr(getattr(self, "mobs", None), "villager_price_level", None)
        if active is None or not callable(getter):
            return 0
        return max(0, min(4, int(getter(str(active[0].villager_id)))))

    def _quote_villager_trade(self, offer: object, level: int | None = None) -> object:
        from villager_reputation import price_cost_count

        level = self._villager_price_level() if level is None else level
        if not level:
            return offer
        costs = tuple(replace(cost, count=price_cost_count(
            cost.count, level, ITEM_DEFINITIONS[cost.item].stack_limit,
        )) for cost in offer.costs)
        label = " + ".join(f"{cost.count} {item_display_name(cost.item)}" for cost in costs)
        label += f" -> {offer.output.count} {item_display_name(offer.output.item)}"
        return replace(offer, costs=costs, display_name=label)

    def _refresh_villager_trade_prices(self, *, force: bool = False) -> None:
        active = getattr(self, "_active_trade", None)
        if active is None or getattr(self, "_trade_committing", False):
            return
        profile, ledger = active
        level = self._villager_price_level()
        token = (str(profile.villager_id), level)
        if not force and token == getattr(self, "_trade_price_token", None):
            return
        base_offers = tuple(profile.profession.offers)
        offers = tuple(self._quote_villager_trade(offer, level) for offer in base_offers)
        self._trade_displayed_offers = offers
        self._trade_price_token = token
        setter = getattr(self.ui, "set_villager_price_level", None)
        if callable(setter):
            setter(level)
        presenter = getattr(self.ui, "show_villager_trade", None)
        if callable(presenter):
            presenter(
                profile, offers=offers,
                uses={offer.key: ledger.uses_for(offer) for offer in base_offers},
                callback=self._execute_trade, preview_callback=self.preview_villager_trade,
                opened=True,
            )

    def _active_trade_is_available(self) -> bool:
        """Keep an open trade attached to one living, reachable resident."""

        active = getattr(self, "_active_trade", None)
        if active is None:
            return False
        context = getattr(self, "_active_trade_context", None)
        if context is None:
            # Compatibility for headless adapters that supply a ledger directly.
            # Every gameplay session created above stores a lifecycle context.
            return True
        try:
            generation, dimension, respawn_revision, villager_id = context
            state = self._active_trade_source
            entity = getattr(state, "entity", None)
            if (
                not self._inventory_open
                or entity is None
                or not bool(getattr(entity, "enabled", False))
                or getattr(getattr(state, "blueprint", None), "key", "") != "villager"
                or bool(getattr(state, "death_started", False))
                or int(getattr(state, "health", 0)) <= 0
                or getattr(state, "pending_dimension", None) is not None
                or int(getattr(state, "generation", 0)) != generation
                or str(self.world.dimension) != dimension
                or str(getattr(state, "resident_dimension", dimension)) != dimension
                or getattr(self.world, "_pending_player_respawn", None) is not None
                or int(getattr(self.player, "respawn_revision", 0)) != respawn_revision
                or int(getattr(self.ui, "health", 20)) <= 0
            ):
                return False
            residents = getattr(getattr(self, "mobs", None), "mobs", None)
            if residents is not None and not any(candidate is state for candidate in residents):
                return False
            live_profile = self._villager_profile_for(state)
            if str(getattr(live_profile, "villager_id", "")) != villager_id:
                return False
            dx = float(entity.x) - float(self.player.x)
            dy = float(entity.y) - float(self.player.y)
            dz = float(entity.z) - float(self.player.z)
            return dx * dx + dy * dy + dz * dz <= BLOCK_REACH * BLOCK_REACH
        except (AttributeError, TypeError, ValueError, RuntimeError):
            return False

    def _validate_open_trade_context(self) -> bool:
        if self._active_trade_is_available():
            return True
        self._active_trade = None
        self._active_trade_source = None
        self._active_trade_context = None
        self._inventory_open = False
        closer = getattr(self.ui, "hide_villager_trade", None)
        if callable(closer):
            closer()
        self._refresh_hotbar()
        locker = getattr(self.player, "set_mouse_locked", None)
        if callable(locker):
            locker(True)
        self.ui.show_status("The villager is out of reach", 1.2)
        return False

    def _active_trade_sound_position(self) -> tuple[float, float, float] | None:
        """Return the active villager's live sound origin, if still available."""

        try:
            state = getattr(self, "_active_trade_source", None)
            entity = getattr(state, "entity", None)
            if entity is None or not bool(getattr(entity, "enabled", True)):
                return None
            if bool(getattr(state, "death_started", False)) or int(
                getattr(state, "health", 1)
            ) <= 0:
                return None
            world_dimension = str(
                getattr(getattr(self, "world", None), "dimension", "overworld")
            )
            resident_dimension = str(
                getattr(state, "resident_dimension", world_dimension)
            )
            if resident_dimension != world_dimension:
                return None
            blueprint = getattr(state, "blueprint", None)
            eye_offset = max(0.0, float(getattr(blueprint, "eye_height", 0.0))) * 0.55
            return (
                float(getattr(entity, "x")),
                float(getattr(entity, "y")) + eye_offset,
                float(getattr(entity, "z")),
            )
        except Exception:
            return None

    def _selected_trade_offer(self, offer_or_index: object) -> object | None:
        if getattr(self, "_active_trade", None) is None:
            return None
        profile, ledger = self._active_trade
        offers = tuple(getattr(getattr(profile, "profession", None), "offers", ()))
        try:
            if isinstance(offer_or_index, int):
                if offer_or_index < 0:
                    return None
                offer = offers[int(offer_or_index)]
            elif isinstance(offer_or_index, str):
                offer = next(value for value in offers if value.key == offer_or_index)
            else:
                offer = next(value for value in offers
                             if value.key == getattr(offer_or_index, "key", None))
                known_quotes = getattr(self, "_trade_displayed_offers", ())
                if offer_or_index != offer and offer_or_index not in known_quotes:
                    return None
        except (IndexError, StopIteration, TypeError, ValueError):
            return None
        return offer if offer in offers else None

    def preview_villager_trade(
        self,
        offer_or_index: object,
        *,
        payment_slots: Sequence[ItemStack | None] | None = None,
        cursor_stack: ItemStack | None = None,
        shift: bool = False,
    ) -> dict[str, object]:
        """Preview one trade without moving payment, output, or stock.

        The UI owns the two payment stacks and the cursor. A successful commit
        returns their next values; only Shift inserts output into the inventory.
        Omitting payment_slots retains the inventory-only extension API.
        """

        inputs = None if payment_slots is None else tuple(payment_slots)
        result: dict[str, object] = {
            "ready": False, "code": "invalid_offer",
            "message": "Invalid trade offer", "uses": 0,
            "max_uses": 0, "missing": (), "output": None,
            "inputs": inputs, "cursor_stack": cursor_stack,
        }
        offer = self._selected_trade_offer(offer_or_index)
        if offer is None:
            return result
        _profile, ledger = self._active_trade
        uses = int(ledger.uses_for(offer))
        quote = getattr(self, "_quote_villager_trade", None)
        if callable(quote):
            offer = quote(offer)
        output = ItemStack(offer.output.item, offer.output.count)
        result.update(uses=uses, max_uses=int(offer.max_uses), output=output)
        if not self._active_trade_is_available():
            result.update(code="unavailable", message="The villager is out of reach")
            return result
        if uses >= int(offer.max_uses):
            result.update(code="out_of_stock", message="This offer is sold out")
            return result
        if inputs is None:
            missing = tuple(
                (cost.item, int(cost.count) - self.inventory.count(cost.item))
                for cost in offer.costs
                if self.inventory.count(cost.item) < int(cost.count)
            )
            if missing:
                result.update(code="missing_items", message="Not enough goods for this trade", missing=missing)
                return result
            simulated = PlayerInventory(
                slots=self.inventory.slot_snapshot(),
                equipment=self.inventory.equipment_snapshot(),
                selected_hotbar_slot=self.inventory.selected_hotbar_slot,
                migration_overflow=self.inventory.migration_overflow,
            )
            for cost in offer.costs:
                simulated.remove(cost.item, cost.count)
            if simulated.insert(output, allow_partial=False) is not None:
                result.update(code="inventory_full", message="Inventory full")
                return result
        else:
            if len(inputs) != 2 or any(
                value is not None and (
                    not isinstance(value, ItemStack)
                    or value.count > ITEM_DEFINITIONS[value.item].stack_limit
                ) for value in inputs
            ):
                return result
            # Minecraft accepts the two payment fields in either order. An
            # unrelated stack in the otherwise unused field blocks the output.
            required = tuple(offer.costs)
            matched: list[int] | None = None
            for order in ((0, 1), (1, 0)):
                if len(required) > 2:
                    break
                if all(
                    inputs[order[index]] is not None
                    and inputs[order[index]].item == cost.item
                    and inputs[order[index]].count >= int(cost.count)
                    for index, cost in enumerate(required)
                ) and all(inputs[index] is None for index in order[len(required):]):
                    matched = list(order[:len(required)])
                    break
            if matched is None:
                missing = tuple(
                    (cost.item, max(0, int(cost.count) - max(
                        (value.count for value in inputs if value is not None and value.item == cost.item),
                        default=0,
                    ))) for cost in required
                )
                result.update(
                    code="missing_items", message="Place the goods in the payment slots",
                    missing=tuple(value for value in missing if value[1] > 0),
                )
                return result
            remaining = list(inputs)
            for index, cost in zip(matched, required):
                paid = remaining[index]
                count = paid.count - int(cost.count)
                remaining[index] = ItemStack(paid.item, count, paid.damage) if count else None
            if shift:
                if self.inventory.available_capacity(output.item, output.damage) < output.count:
                    result.update(code="inventory_full", message="Inventory full")
                    return result
            elif cursor_stack is None:
                result["cursor_stack"] = output
            elif (
                cursor_stack.item == output.item
                and cursor_stack.damage == output.damage
                and cursor_stack.count + output.count <= ITEM_DEFINITIONS[output.item].stack_limit
            ):
                result["cursor_stack"] = ItemStack(
                    output.item, cursor_stack.count + output.count, output.damage,
                )
            else:
                result.update(code="cursor_full", message="Put down the item on your cursor")
                return result
            result["inputs"] = tuple(remaining)
        result.update(ready=True, code="ready", message="Click the result to trade")
        return result

    def _execute_trade(
        self,
        offer_or_index: object,
        *,
        payment_slots: Sequence[ItemStack | None] | None = None,
        cursor_stack: ItemStack | None = None,
        shift: bool = False,
    ) -> bool | dict[str, object]:
        preview = self.preview_villager_trade(
            offer_or_index, payment_slots=payment_slots,
            cursor_stack=cursor_stack, shift=shift,
        )
        success = bool(preview["ready"]) and not bool(getattr(self, "_trade_committing", False))
        if success:
            self._trade_committing = True
            try:
                offer = self._selected_trade_offer(offer_or_index)
                _profile, ledger = self._active_trade
                if payment_slots is None:
                    # The shared ledger uses spatial remove/insert for the
                    # PlayerInventory, preserving existing tool wear and slots.
                    quoted_offer = self._quote_villager_trade(offer)
                    if quoted_offer == offer:
                        success = bool(ledger.execute(self.inventory, offer).success)
                    else:
                        result = execute_trade(
                            self.inventory, quoted_offer, uses=ledger.uses_for(offer),
                        )
                        success = bool(result.success)
                        if success:
                            ledger._uses[offer.key] = result.plan.uses_after
                elif shift:
                    success = self.inventory.insert(
                        preview["output"], allow_partial=False,
                    ) is None
                if success and payment_slots is not None:
                    ledger._uses[offer.key] = int(preview["uses"]) + 1
            finally:
                self._trade_committing = False
            if not success:
                preview.update(code="commit_failed", message="Could not complete the trade")
        if success:
            quote = getattr(self, "_quote_villager_trade", None)
            shown_offer = quote(offer) if callable(quote) else offer
            message = f"Trade complete: {shown_offer.display_name}"
            self._serialize_villager_state()
            self._play_effect("villager.trade", self._active_trade_sound_position())
            self.ui.show_status(message, 1.2)
        else:
            message = str(preview["message"])
            self._play_effect("villager.no", self._active_trade_sound_position())
            self.ui.show_status(message, 1.0)
        if payment_slots is not None:
            # The UI applies both ownership changes before repainting. Calling
            # its presenter here would expose the old payments after stock moved.
            return {
                "success": success, "message": message,
                "inputs": preview["inputs"] if success else tuple(payment_slots),
                "cursor_stack": preview["cursor_stack"] if success else cursor_stack,
            }
        if success:
            self._sync_inventory_ui()
        self._refresh_villager_trade_prices(force=True)
        return success

    def _generated_chest_loot(
        self,
        hit: RaycastHit,
    ) -> tuple[tuple[str, int, int, int], str, tuple[ItemStack, ...]]:
        """Resolve one structure container without mutating inventory state."""

        x, y, z = hit.voxel
        dimension = str(getattr(hit, "dimension", self.world.dimension))
        key = (dimension, x, y, z)
        state = getattr(self.world, "_dimension_states", {}).get(dimension, {})
        generator = state.get("generator", self.world.generator)
        modifications = state.get("modifications", getattr(self.world, "modifications", {}))
        if key in self._looted_chests:
            return key, "Chest", ()

        # A modification containing CHEST means the player placed/replaced this
        # block.  It must not inherit structure loot merely because its position
        # happens to coincide with a deterministic structure coordinate.
        modification = modifications.get((x, y, z))
        player_placed = bool(modification and modification[0] == CHEST)
        is_portal_loot = bool(
            not player_placed
            and dimension == "overworld"
            and hasattr(generator, "is_ruined_portal_chest")
            and generator.is_ruined_portal_chest(x, y, z)
        )

        village_chest = None
        stronghold_chest = None
        if not player_placed and dimension == "overworld" and hasattr(generator, "stronghold_chest_at"):
            stronghold_chest = generator.stronghold_chest_at(x, y, z)
        if (
            not player_placed
            and dimension == "overworld"
            and hasattr(generator, "village_chest_at")
        ):
            village_chest = generator.village_chest_at(x, y, z)

        mineshaft_chest = None
        if (
            not player_placed
            and dimension == "overworld"
            and hasattr(generator, "mineshaft_chest_at")
        ):
            mineshaft_chest = generator.mineshaft_chest_at(x, y, z)

        nether_structure_chest = None
        if (
            not player_placed
            and dimension in ("nether", "end")
            and hasattr(generator, "structure_chest_at")
        ):
            nether_structure_chest = generator.structure_chest_at(
                x, y, z
            )

        if is_portal_loot:
            loot = generated_chest_loot(
                "portal",
                world_seed=getattr(generator, "seed", WORLD_SEED),
                dimension=dimension,
                position=(x, y, z),
                chest_seed=getattr(generator, "seed", WORLD_SEED),
            )
            title = "Ruined-Portal-Chest"
        elif stronghold_chest is not None:
            loot = generated_chest_loot(
                stronghold_chest.kind,
                world_seed=getattr(generator, "seed", WORLD_SEED),
                dimension=dimension, position=(x, y, z),
                chest_seed=stronghold_chest.seed,
            )
            title = "Stronghold Chest"
        elif village_chest is not None:
            loot = generated_chest_loot(
                village_chest.kind,
                world_seed=getattr(generator, "seed", WORLD_SEED),
                dimension=dimension,
                position=(x, y, z),
                chest_seed=village_chest.seed,
            )
            title = "Village Chest"
        elif mineshaft_chest is not None:
            loot = generated_chest_loot(
                mineshaft_chest.kind,
                world_seed=getattr(generator, "seed", WORLD_SEED),
                dimension=dimension,
                position=(x, y, z),
                chest_seed=mineshaft_chest.seed,
            )
            title = "Mineshaft Chest"
        elif nether_structure_chest is not None:
            structure_kind = str(nether_structure_chest.kind)
            loot = generated_chest_loot(
                structure_kind,
                world_seed=getattr(generator, "seed", WORLD_SEED),
                dimension=dimension,
                position=(x, y, z),
                chest_seed=nether_structure_chest.seed,
            )
            title = {"fortress": "Nether Fortress Chest", "bastion": "Bastion Chest",
                     "end_city": "End City Chest", "end_ship": "End Ship Chest"}.get(structure_kind, "Chest")
        else:
            loot = ()
            title = "Chest"
        return key, title, loot

    def _open_chest(self, hit: RaycastHit) -> bool:
        if hit.block_id == 131:
            key, title, loot = (self.world.dimension, *hit.voxel), "Shulker Box", ()
        else:
            key, title, loot = self._generated_chest_loot(hit)
        if not self._station_is_available(key, hit.block_id):
            return False
        try:
            chest = (self._station_store().get_or_create_shulker_box(key) if hit.block_id == 131
                     else self._station_store().get_or_create_chest(key, initial_stacks=loot))
        except ValueError as exc:
            self.ui.show_status(f"Chest unavailable: {exc}", 1.5)
            return False
        if hit.block_id == CHEST:
            self._looted_chests.add(key)
        self._inventory_open = True
        self._crafting_table_mode = self._furnace_mode = False
        self._crafting_table_station = self._furnace_station = None
        self._chest_mode = True
        self._chest_block_id = hit.block_id
        self._chest_station = key
        presenter = getattr(self.ui, "show_inventory", None)
        if callable(presenter):
            presenter(True, chest_state=chest, chest_title=title)
        locker = getattr(self.player, "set_mouse_locked", None)
        if callable(locker):
            locker(False)
        self._sync_inventory_ui()
        return True

    def _show_chest_loot(
        self,
        title: str,
        stacks: tuple[ItemStack, ...],
    ) -> None:
        presenter = getattr(self.ui, "show_chest_loot", None)
        if callable(presenter):
            presenter(title, stacks)
            return
        if stacks:
            summary = ", ".join(
                f"{stack.display_name} x{stack.count}" for stack in stacks
            )
            self.ui.show_status(f"{title}: {summary}", 3.0)
        else:
            self.ui.show_status("The chest is empty", 0.9)

    @staticmethod
    def _frame_cells_x(x0: int, y0: int, z: int) -> tuple[list[tuple[int, int, int]], list[tuple[int, int, int]]]:
        frame = [(x0, y, z) for y in range(y0, y0 + 5)]
        frame += [(x0 + 3, y, z) for y in range(y0, y0 + 5)]
        frame += [(x, y0, z) for x in (x0 + 1, x0 + 2)]
        frame += [(x, y0 + 4, z) for x in (x0 + 1, x0 + 2)]
        inside = [(x, y, z) for x in (x0 + 1, x0 + 2) for y in range(y0 + 1, y0 + 4)]
        return frame, inside

    @staticmethod
    def _required_frame_cells_x(
        x0: int, y0: int, z: int
    ) -> list[tuple[int, int, int]]:
        """Return Vanilla's ten required blocks; the four corners are optional."""

        required = [
            (x, y0, z) for x in (x0 + 1, x0 + 2)
        ]
        required += [
            (x, y0 + 4, z) for x in (x0 + 1, x0 + 2)
        ]
        required += [
            (x, y, z)
            for x in (x0, x0 + 3)
            for y in range(y0 + 1, y0 + 4)
        ]
        return required

    @staticmethod
    def _frame_cells_z(x: int, y0: int, z0: int) -> tuple[list[tuple[int, int, int]], list[tuple[int, int, int]]]:
        frame = [(x, y, z0) for y in range(y0, y0 + 5)]
        frame += [(x, y, z0 + 3) for y in range(y0, y0 + 5)]
        frame += [(x, y0, z) for z in (z0 + 1, z0 + 2)]
        frame += [(x, y0 + 4, z) for z in (z0 + 1, z0 + 2)]
        inside = [(x, y, z) for z in (z0 + 1, z0 + 2) for y in range(y0 + 1, y0 + 4)]
        return frame, inside

    @staticmethod
    def _required_frame_cells_z(
        x: int, y0: int, z0: int
    ) -> list[tuple[int, int, int]]:
        """Return Vanilla's ten required blocks; the four corners are optional."""

        required = [
            (x, y0, z) for z in (z0 + 1, z0 + 2)
        ]
        required += [
            (x, y0 + 4, z) for z in (z0 + 1, z0 + 2)
        ]
        required += [
            (x, y, z)
            for z in (z0, z0 + 3)
            for y in range(y0 + 1, y0 + 4)
        ]
        return required

    @staticmethod
    def _existing_block_ids(*names: str) -> tuple[int, ...]:
        return tuple(
            dict.fromkeys(
                int(value)
                for name in names
                if isinstance((value := getattr(block_catalog, name, None)), int)
            )
        )

    @classmethod
    def _door_block_ids(cls) -> tuple[int, ...]:
        return cls._existing_block_ids(
            "OAK_DOOR",
            "OAK_DOOR_TOP",
            "OAK_DOOR_UPPER",
            "OAK_DOOR_OPEN",
            "OAK_DOOR_TOP_OPEN",
            "OAK_DOOR_OPEN_TOP",
            "OAK_DOOR_UPPER_OPEN",
        )

    @classmethod
    def _open_door_block_ids(cls) -> tuple[int, ...]:
        return cls._existing_block_ids(
            "OAK_DOOR_OPEN",
            "OAK_DOOR_TOP_OPEN",
            "OAK_DOOR_OPEN_TOP",
            "OAK_DOOR_UPPER_OPEN",
        )

    @classmethod
    def _bed_block_ids(cls) -> tuple[int, ...]:
        return cls._existing_block_ids(
            "BED",
            "BED_HEAD",
            "RED_BED_HEAD",
            "VILLAGE_WHITE_BED",
            "VILLAGE_WHITE_BED_HEAD",
            "VILLAGE_YELLOW_BED",
            "VILLAGE_YELLOW_BED_HEAD",
        )

    def _bed_pair_for(
        self,
        clicked: tuple[int, int, int],
    ) -> tuple[tuple[int, int, int], tuple[int, int, int]] | None:
        block_id = self.world.get_block(*clicked)
        if block_id not in self._bed_block_ids():
            return None
        rotation_getter = getattr(self.world, "get_rotation", None)
        facing = int(rotation_getter(*clicked)) if callable(rotation_getter) else 0
        dx, _dy, dz = horizontal_facing_vector(facing)
        head_ids = frozenset(getattr(block_catalog, "BED_HEAD_BLOCK_IDS", ()))
        foot_ids = frozenset(getattr(block_catalog, "BED_FOOT_BLOCK_IDS", ()))
        if block_id in head_ids:
            foot = (clicked[0] - dx, clicked[1], clicked[2] - dz)
            return (foot, clicked) if self.world.get_block(*foot) in foot_ids else None
        head = (clicked[0] + dx, clicked[1], clicked[2] + dz)
        if self.world.get_block(*head) in head_ids:
            return clicked, head
        # Compatibility for village saves created before distinct head IDs.
        for candidate in (
            head,
            (clicked[0] - dx, clicked[1], clicked[2] - dz),
        ):
            if self.world.get_block(*candidate) == block_id:
                return clicked, candidate
        return None

    @staticmethod
    def _shift_held() -> bool:
        return bool(held_keys["shift"] or held_keys["left shift"])

    def _set_blocks_atomically(
        self,
        edits: Sequence[tuple[int, int, int, int, int]],
    ) -> bool:
        """Apply a small multi-cell object or restore every prior cell."""

        previous = tuple(
            (
                x,
                y,
                z,
                int(self.world.get_block(x, y, z)),
                int(getattr(self.world, "get_rotation", lambda *_: 0)(x, y, z)),
            )
            for x, y, z, _block, _rotation in edits
        )
        setter = getattr(self.world, "set_blocks", None)
        if callable(setter):
            setter(edits)
        else:
            for edit in edits:
                self.world.set_block(*edit)
        if all(
            int(self.world.get_block(x, y, z)) == int(block_id)
            for x, y, z, block_id, _rotation in edits
        ):
            return True
        if callable(setter):
            setter(previous)
        else:
            for edit in previous:
                self.world.set_block(*edit)
        return False

    def _live_end_target(self, block_ids: Sequence[int]) -> RaycastHit | None:
        hit = self.current_hit
        if (hit is None or hit.block_id not in block_ids
                or float(getattr(hit, "distance", 0.0)) > BLOCK_REACH
                or self.world.get_block(*hit.voxel) != hit.block_id
                or self._mob_is_primary_target()):
            return None
        return hit

    def _try_ignite_nether_portal(self) -> bool:
        held = self.selected_item_stack
        if held is None or held.item != "flint_and_steel":
            return False
        hit = self._live_end_target((OBSIDIAN,))
        if hit is None or hit.previous is None or not any(hit.normal):
            return False
        if self._ignite_nearby_portal(required_interior=hit.previous, report_failure=False):
            self._wear_selected(expected=held)
            return True
        return False

    def _restore_taken_stack(self, stack: ItemStack, preferred_slot: int) -> None:
        remainder = self.inventory.insert(stack, preferred_slots=(preferred_slot,))
        if remainder is not None:
            self.inventory.add_stacks((remainder,))

    def _try_insert_end_eye(self) -> bool:
        held = self.selected_item_stack
        if held is None or held.item != "ender_eye":
            return False
        hit = self._live_end_target((127, 128))
        if hit is None:
            return False
        if hit.block_id == 128:
            return True  # A filled frame neither consumes nor throws an eye.
        from end_portals import find_completed_end_portal
        rotation = getattr(self.world, "get_rotation", lambda *_: 0)
        ring = find_completed_end_portal(
            hit.voxel,
            lambda x, y, z: 128 if (x, y, z) == hit.voxel else self.world.get_block(x, y, z),
            rotation,
        )
        edits = [(*hit.voxel, 128, int(rotation(*hit.voxel)))]
        if ring is not None:
            # The completed ring replaces its full interior. World callbacks
            # retain contents of any replaced container as normal item drops.
            edits.extend((*cell, 129, 0) for cell in ring.interior)
        slot = int(self.inventory.selected_hotbar_slot)
        taken = self.inventory.extract_slot(slot, 1)
        if taken is None:
            return False
        try:
            changed = self._set_blocks_atomically(tuple(edits))
        except Exception:
            # A post-commit observer may fail after placing the eye. Only
            # return it when the world still lacks that eye.
            if self.world.get_block(*hit.voxel) != 128:
                self._restore_taken_stack(taken, slot)
            raise
        if not changed:
            self._restore_taken_stack(taken, slot)
            return False
        self._sync_inventory_ui()
        self._play_effect("end_portal.eye_place", hit.voxel)
        self.ui.show_status("End portal activated" if len(edits) == 10 else "Eye of Ender placed", 1.3)
        return True

    def _try_throw_ender_eye(self) -> bool:
        held = self.selected_item_stack
        if held is None or held.item != "ender_eye" or self.world.dimension != "overworld":
            return False
        if self.current_hit is not None and self.current_hit.block_id in (127, 128):
            return False
        nearest = getattr(getattr(self.world, "generator", None), "nearest_stronghold", None)
        if not callable(nearest):
            return False
        from end_portals import searching_eye_target
        token = self._pearl_world_token()
        try:
            plan = nearest(float(self.player.x), float(self.player.z))
            center = tuple(getattr(plan, "portal_center"))
            start = tuple(float(value) for value in camera.world_position)
            target = searching_eye_target(start, tuple(float(value) + .5 for value in center))
            entity = Entity(name="searching_ender_eye", model="quad", texture=self._item_texture("ender_eye"),
                            position=start, scale=.25, collider=None, double_sided=True)
            from item_visuals import configure_item_shader
            configure_item_shader(entity, entity.texture, brightness=float(getattr(self.world, "world_brightness", 1.0)))
        except (AttributeError, TypeError, ValueError, RuntimeError):
            return False
        if self.selected_item_stack is not held or self._pearl_world_token() != token:
            destroy(entity)
            return False
        if not self._remove_held_item("ender_eye"):
            destroy(entity)
            return False
        eyes = getattr(self, "_ender_eyes", [])
        self._ender_eyes = eyes
        if len(eyes) >= 16:
            oldest = eyes.pop(0)
            destroy(oldest.entity)
            if oldest.recoverable:
                self._drop_owned_stack(ItemStack("ender_eye"), oldest.target, oldest.dimension)
        eyes.append(SearchingEnderEye(entity, token[0], token[1], start, target,
                                      self._drop_rng.random() < .8))
        self._sync_inventory_ui()
        self._play_effect("ender_eye.launch", start)
        self.ui.show_status("The eye is searching for the nearest stronghold", 1.3)
        return True

    def _update_ender_eyes(self, dt: float) -> None:
        from end_portals import searching_eye_position
        eyes = tuple(getattr(self, "_ender_eyes", ()))
        if not eyes:
            return
        token = self._pearl_world_token()
        kept = []
        for eye in eyes:
            if ((eye.dimension, eye.dimension_revision) != token
                    or int(getattr(self.ui, "health", 20)) <= 0):
                destroy(eye.entity)
                continue
            eye.age += max(0.0, float(dt))
            eye.entity.position = searching_eye_position(eye.start, eye.target, eye.age)
            eye.entity.rotation_y = eye.age * 120
            if eye.age < 4.0:
                kept.append(eye)
            else:
                destroy(eye.entity)
                if eye.recoverable:
                    self._drop_owned_stack(ItemStack("ender_eye"), eye.target, eye.dimension)
        self._ender_eyes = kept

    def _drop_owned_stack(self, stack: ItemStack, position: Sequence[float], dimension: str) -> object | None:
        try:
            return self.spawn_item_drop(stack.item, position, count=stack.count, damage=stack.damage,
                                        contents=stack.contents, dimension=dimension)
        except Exception:
            self.inventory.add_stacks((stack,))
            return None

    def _frame_state(self, hit: RaycastHit) -> object:
        key = (self.world.dimension, *hit.voxel)
        state = self._station_store().get_or_create_item_frame(
            key, initial_item=ItemStack("elytra") if hit.block_id == 133 else None)
        if hit.block_id == 133:
            yaw = int(getattr(self.world, "get_rotation", lambda *_: 0)(*hit.voxel))
            self.world.set_block(*hit.voxel, 132, yaw)
        return state

    def _try_use_item_frame(self) -> bool:
        hit = self._live_end_target((132, 133))
        if hit is None:
            return False
        try:
            state = self._frame_state(hit)
        except ValueError as exc:
            self.ui.show_status(str(exc), 1.0)
            return True
        key = (self.world.dimension, *hit.voxel)
        if state.item is not None:
            self._station_store().rotate_frame_item(key)
        else:
            held = self.selected_item_stack
            if held is None:
                return True
            slot = int(self.inventory.selected_hotbar_slot)
            taken = self.inventory.extract_slot(slot, 1)
            if taken is None:
                return True
            if not self._station_store().set_frame_item(key, taken):
                self._restore_taken_stack(taken, slot)
                return True
            self._sync_inventory_ui()
        self._invalidate_item_frames()
        return True

    def _try_take_item_frame(self) -> bool:
        hit = self._live_end_target((132, 133))
        if hit is None:
            return False
        state = self._frame_state(hit)
        key = (self.world.dimension, *hit.voxel)
        if state.item is not None:
            stack = self._station_store().take_frame_item(key)
            self._drop_owned_stack(stack, tuple(value + .5 for value in hit.voxel), self.world.dimension)
        else:
            if not self.world.set_block(*hit.voxel, AIR, 0):
                return True
            self._release_station_contents(self.world.dimension, hit.voxel, 132)
            self._drop_owned_stack(ItemStack(block_item_key(132)), tuple(value + .5 for value in hit.voxel), self.world.dimension)
        self._invalidate_item_frames()
        return True

    def _invalidate_item_frames(self) -> None:
        visual = getattr(self, "_item_frame_visuals", None)
        if visual is not None:
            visual.invalidate()

    def _update_item_frame_visuals(self, dt: float) -> None:
        if not getattr(self.world, "chunks", None):
            visual = getattr(self, "_item_frame_visuals", None)
            if visual is not None:
                visual.clear()
            return
        if getattr(self, "_item_frame_visuals", None) is None:
            from item_frames import ItemFrameVisuals
            self._item_frame_visuals = ItemFrameVisuals()
        self._item_frame_visuals.update(self, dt)

    def _try_hit_end_crystal(self) -> bool:
        hit = self._live_end_target((135,))
        return hit is not None and self._destroy_end_crystal(hit.voxel)

    def _destroy_end_crystal(self, position: Sequence[int]) -> bool:
        voxel = tuple(map(int, position))
        dimension = str(self.world.dimension)
        if self.world.get_block(*voxel) != 135 or not self.world.set_block(*voxel, AIR, 0):
            return False
        self._notify_end_crystal_destroyed(dimension, voxel)
        return True

    def _notify_end_crystal_destroyed(self, dimension: str, voxel: tuple[int, int, int]) -> bool:
        key = (dimension, *voxel)
        seen = getattr(self, "_destroyed_crystal_notifications", set())
        self._destroyed_crystal_notifications = seen
        if key in seen:
            return False
        seen.add(key)
        boss = getattr(getattr(self, "mobs", None), "end_boss", None)
        notify = getattr(boss, "on_crystal_destroyed", None)
        fresh = True
        if dimension == "end":
            if callable(notify):
                fresh = bool(notify(voxel))
            else:
                marker = getattr(self.world, "mark_end_crystal_destroyed", None)
                if callable(marker):
                    fresh = bool(marker(voxel))
        explode = getattr(getattr(self, "explosives", None), "explode", None)
        if fresh and dimension == self.world.dimension and callable(explode):
            explode(tuple(value + .5 for value in voxel), dimension=dimension,
                    source="End Crystal", radius=6.0, damage_radius=12.0, max_damage=24)
        return fresh

    def _try_ignite_fire(self) -> bool:
        """Light the targeted block face with the actual selected tool."""

        held = self.selected_item_stack
        hit = self.current_hit
        if held is None or held.item != "flint_and_steel" or hit is None:
            return False
        # A stale target must not ignite a now-empty or changed surface.
        if self.world.get_block(*hit.voxel) != hit.block_id:
            return False
        target = hit.previous
        if target is None or not any(hit.normal):
            return False
        igniter = getattr(self.world, "ignite_fire", None)
        if not callable(igniter) or not igniter(target):
            return False
        self._wear_selected(expected=held)
        self.ui.show_status("Fire lit", 0.8)
        self._force_raycast = True
        return True

    def _try_extinguish_fire(self) -> bool:
        """Punch out a flame immediately without drops or tool wear."""

        hit = getattr(self, "current_fire_hit", None) or self.current_hit
        fire_id = getattr(block_catalog, "FIRE", None)
        if hit is None or fire_id is None or hit.block_id != fire_id:
            return False
        if self.world.get_block(*hit.voxel) != fire_id:
            return False
        anchor = getattr(self, "current_anchor_hit", None)
        if anchor is not None and anchor.distance + 0.02 < hit.distance:
            return False
        mob = self.current_mob_hit
        if mob is not None and mob.distance + 0.02 < hit.distance:
            return False
        extinguish = getattr(self.world, "extinguish_fire", None)
        changed = (
            bool(extinguish(hit.voxel)) if callable(extinguish)
            else bool(self.world.set_block(*hit.voxel, AIR, 0))
        )
        if changed:
            self.ui.show_status("Fire extinguished", 0.7)
            self._force_raycast = True
        return changed

    def _try_ignite_tnt(self) -> bool:
        tnt_id = getattr(block_catalog, "TNT", None)
        if not isinstance(tnt_id, int) or self.explosives is None:
            return False
        hit = self.current_hit
        if hit is None or hit.block_id != tnt_id:
            return False
        held = self.selected_item_stack
        if held is None or held.item != "flint_and_steel":
            return False
        igniter = getattr(self.explosives, "ignite", None)
        primed = (
            igniter(hit.voxel, dimension=self.world.dimension, owner=self.player)
            if callable(igniter)
            else None
        )
        if primed is None:
            return False
        self._wear_selected(expected=held)
        self.ui.show_status("TNT lit! Four seconds to detonation.", 1.0)
        self._force_raycast = True
        return True

    def _try_toggle_door(self) -> bool:
        hit = self.current_hit
        door_ids = self._door_block_ids()
        if hit is None or hit.block_id not in door_ids:
            return False
        pair = find_door_pair(hit.voxel, self.world.get_block, door_ids)
        if pair is None:
            self.ui.show_status("This door is incomplete", 0.8)
            return False
        key = (self.world.dimension, *pair.lower)
        getter = getattr(self.world, "get_rotation", None)
        facing = int(getter(*pair.lower)) if callable(getter) else 0
        visual_state_getter = getattr(
            getattr(self, "door_visuals", None), "state_for", None
        )
        existing = (
            visual_state_getter(pair.lower)
            if callable(visual_state_getter)
            else None
        )
        if existing is None:
            # This cache stores the state originally submitted to the visual
            # controller and is not advanced every frame.  After dimension or
            # chunk eviction it can still say ``open=True, openness=0`` even
            # though the persisted IDs represent a fully open door.  Rebuild
            # the settled endpoint from the authoritative lower block ID so a
            # subsequent close starts at openness 1 and visibly animates.
            current_lower = int(self.world.get_block(*pair.lower))
            existing = DoorAnimationState.settled(
                pair.lower,
                facing,
                open=current_lower in self._open_door_block_ids(),
            )

        state = toggle_door(existing)
        closed_lower = getattr(block_catalog, "OAK_DOOR", hit.block_id)
        closed_upper = getattr(
            block_catalog,
            "OAK_DOOR_TOP",
            getattr(block_catalog, "OAK_DOOR_UPPER", closed_lower),
        )
        open_lower = getattr(block_catalog, "OAK_DOOR_OPEN", closed_lower)
        open_upper = getattr(
            block_catalog,
            "OAK_DOOR_TOP_OPEN",
            getattr(
                block_catalog,
                "OAK_DOOR_OPEN_TOP",
                getattr(block_catalog, "OAK_DOOR_UPPER_OPEN", open_lower),
            ),
        )
        lower_id, upper_id = (
            (open_lower, open_upper) if state.open else (closed_lower, closed_upper)
        )
        if not self._set_blocks_atomically(
            (
                (*pair.lower, int(lower_id), facing),
                (*pair.upper, int(upper_id), facing),
            )
        ):
            return False
        self._play_effect(
            "block.wooden_door.open" if state.open else "block.wooden_door.close",
            (pair.lower[0] + 0.5, pair.lower[1] + 0.8, pair.lower[2] + 0.5),
        )
        self._door_states[key] = state
        visual_setter = getattr(getattr(self, "door_visuals", None), "set_state", None)
        if not callable(visual_setter):
            visual_setter = getattr(getattr(self, "door_visuals", None), "start_animation", None)
        if callable(visual_setter):
            visual_setter(state)
        self.ui.show_status("Door opened" if state.open else "Door closed", 0.55)
        return True

    def _try_use_bed(self) -> bool:
        hit = self.current_hit
        if hit is None or hit.block_id not in self._bed_block_ids():
            return False
        can_sleep_here = str(self.world.dimension) == "overworld"
        result = resolve_bed_interaction(
            dimension=str(self.world.dimension),
            is_night=(
                can_sleep_here
                and bool(getattr(self.atmosphere, "is_night", False))
            ),
            shift_held=self._shift_held(),
        )
        if result.action is BedInteractionAction.PLACE_BLOCK:
            return False
        if result.action is BedInteractionAction.EXPLODE:
            from bed_explosions import detonate_bed

            outcome = detonate_bed(
                self.world,
                clicked=hit.voxel,
                bed_cells=self._bed_pair_for(hit.voxel) or (hit.voxel,),
                explosives=self.explosives,
                owner=self.player,
            )
            self._force_raycast = True
            if not outcome.exploded:
                self.ui.show_status("Cannot use this bed", 1.1)
            return True
        x, y, z = hit.voxel
        self.respawn_point = RespawnPoint(self.world.dimension, x, y + 1, z)
        self._present_respawn_point()
        if result.skip_to_morning:
            sleeper = getattr(self.atmosphere, "sleep_until_morning", None)
            if callable(sleeper):
                sleeper()
            self.ui.show_status("Slept and set your respawn point", 1.1)
        elif can_sleep_here:
            self.ui.show_status("Respawn point set. You can sleep at night.", 1.1)
        else:
            self.ui.show_status(
                "Respawn point set. You can sleep in the Overworld.",
                1.1,
            )
        return True

    def respawn_position(self) -> tuple[float, float, float]:
        point = self.respawn_point
        if point is not None and point.dimension == self.world.dimension:
            bed_still_exists = self.world.get_block(
                point.x, point.y - 1, point.z
            ) in self._bed_block_ids()
            solid = getattr(self.world, "is_solid", None)
            body_clear = (
                not bool(solid(point.x, point.y, point.z))
                and not bool(solid(point.x, point.y + 1, point.z))
                if callable(solid)
                else True
            )
            if bed_still_exists and body_clear:
                return float(point.x) + 0.5, float(point.y), float(point.z) + 0.5
        spawn = getattr(self.world, "spawn_position", None)
        return tuple(spawn()) if callable(spawn) else (0.5, 2.0, 0.5)  # type: ignore[return-value]

    def respawn_target(self) -> RespawnPoint | tuple[float, float, float]:
        """Preserve a saved bed's owning dimension for the death coordinator.

        ``respawn_position`` remains the tuple-only compatibility helper for
        extensions which ask for an immediately usable point in the active
        dimension.  The production UI instead passes this structured target
        to the world's asynchronous respawn lifecycle, which validates the
        bed only after its destination chunk has streamed back in.
        """

        if self.respawn_point is not None:
            return self.respawn_point
        spawn = getattr(self.world, "spawn_position", None)
        return tuple(spawn()) if callable(spawn) else (0.5, 2.0, 0.5)  # type: ignore[return-value]

    def _ignite_nearby_portal(self, *, required_interior: tuple[int, int, int] | None = None, report_failure: bool = True) -> bool:
        if not self.has_flint_and_steel:
            self.ui.show_status("Find flint and steel in the portal chest", 1.8)
            return False

        if self.current_hit is not None:
            anchor_x, anchor_y, anchor_z = self.current_hit.voxel
        else:
            anchor_x = math.floor(self.player.x)
            anchor_y = math.floor(self.player.y)
            anchor_z = math.floor(self.player.z)

        offsets = sorted(
            (
                (a, b, plane)
                for plane in range(-1, 2)
                for a in range(-2, 3)
                for b in range(-2, 3)
            ),
            key=lambda value: (abs(value[0]) + abs(value[1]) + abs(value[2]), value),
        )
        checked: set[PortalRectangle] = set()
        for horizontal_offset, vertical_offset, plane_offset in offsets:
            seeds = (
                (
                    "x",
                    (
                        anchor_x + horizontal_offset,
                        anchor_y + vertical_offset,
                        anchor_z + plane_offset,
                    ),
                ),
                (
                    "z",
                    (
                        anchor_x + plane_offset,
                        anchor_y + vertical_offset,
                        anchor_z + horizontal_offset,
                    ),
                ),
            )
            for axis, seed in seeds:
                portal = find_portal_rectangle(self.world.get_block, seed, axis)
                if portal is None or portal in checked:
                    continue
                checked.add(portal)
                inside = portal.inside_cells()
                if required_interior is not None and required_interior not in inside:
                    continue
                if all(self.world.get_block(*cell) == NETHER_PORTAL for cell in inside):
                    continue
                changed = self.world.set_blocks(
                    (x, y, z, NETHER_PORTAL, 0) for x, y, z in inside
                )
                if not changed and not all(
                    self.world.get_block(*cell) == NETHER_PORTAL for cell in inside
                ):
                    continue
                outer_width, outer_height = portal.outer_size
                self.ui.show_status(
                    f"Nether portal lit ({outer_width}×{outer_height}). Step through to travel.",
                    2.6,
                )
                self._force_raycast = True
                return True
        if report_failure:
            self.ui.show_status(
                "No valid obsidian frame in reach (4×5 to 23×23)",
                1.8,
            )
        return False

    def _place_selected_block(self) -> bool:
        if self._mob_is_primary_target():
            return False
        hit = getattr(self, "current_anchor_hit", None) or self.current_hit
        if hit is None or hit.previous is None:
            return False
        if hit.block_id in (block_catalog.FIRE, NETHER_PORTAL):
            return False
        placement = hit.previous
        selected = self.selected_block_id
        if selected == AIR:
            return False
        # A raw liquid surface is not structural support. The second ray above
        # must reach a solid submerged block; otherwise placing in the air cell
        # directly above water/lava is deliberately rejected.
        if (
            selected not in (WATER, LAVA)
            and getattr(self, "current_anchor_hit", None) is None
            and self.current_hit is not None
            and self.current_hit.block_id in (WATER, LAVA)
        ):
            self.ui.show_status("Blocks need a solid surface beneath them", 0.9)
            return False
        if self.world.get_block(*placement) not in (AIR, WATER, LAVA, block_catalog.FIRE):
            return False
        if selected == block_catalog.POPPY:
            px, py, pz = placement
            if (
                self.world.get_block(*placement) not in (AIR, block_catalog.FIRE)
                or self.world.get_block(px, py - 1, pz) not in (
                    block_catalog.GRASS, block_catalog.DIRT, block_catalog.FARMLAND,
                )
            ):
                self.ui.show_status("Plant poppies on open dirt, grass or farmland", 1.0)
                return False
        inventory_item = placement_item_key(selected)
        if block_id_from_item(self.selected_item_key or "") == selected:
            inventory_item = self.selected_item_key
        legacy_selection = self.selected_index != int(
            getattr(self.inventory, "selected_hotbar_slot", 0)
        )
        if (
            not legacy_selection
            and self.selected_item_key != inventory_item
        ) or not self.inventory.has(inventory_item):
            self.ui.show_status(
                f"No {item_display_name(inventory_item)} in your inventory",
                1.0,
            )
            return False
        if selected not in (WATER, LAVA, block_catalog.POPPY, block_catalog.MAGENTA_WALL_BANNER) and self.player.intersects_block(placement):
            self.ui.show_status("You are standing here", 0.8)
            return False

        if selected in (WATER, LAVA):
            return self._place_bucket_fluid(placement, selected)

        yaw = int(math.floor((float(self.player.rotation_y) + 45.0) / 90.0)) & 3
        if selected == block_catalog.MAGENTA_WALL_BANNER:
            normal = tuple(map(int, hit.normal))
            directions = {(0, 0, 1): 0, (1, 0, 0): 1, (0, 0, -1): 2, (-1, 0, 0): 3}
            if normal not in directions or not is_solid_block(self.world.get_block(*hit.voxel)):
                self.ui.show_status("Banners need a solid wall", 1.0)
                return False
            yaw = directions[normal]
        if selected == block_catalog.VILLAGE_TORCH:
            normal = tuple(map(int, hit.normal))
            directions = {(0, 0, 1): 0, (1, 0, 0): 1, (0, 0, -1): 2, (-1, 0, 0): 3}
            if (self.world.get_block(*placement) not in (AIR, block_catalog.FIRE)
                    or not is_solid_block(self.world.get_block(*hit.voxel))
                    or normal not in (*directions, (0, 1, 0))):
                self.ui.show_status("Torches need solid ground or a wall", 1.0)
                return False
            if normal in directions:
                selected = block_catalog.VILLAGE_WALL_TORCH
                yaw = directions[normal]
        if selected in (131, 132):
            if selected == 132:
                normal = tuple(map(int, hit.normal))
                directions = {(0, 0, 1): 0, (1, 0, 0): 1, (0, 0, -1): 2, (-1, 0, 0): 3}
                if normal not in directions or not is_solid_block(self.world.get_block(*hit.voxel)):
                    self.ui.show_status("Item frames need a solid wall", 1.0)
                    return False
                yaw = directions[normal]
            return self._place_portable_station(placement, selected, yaw)
        if selected in self._door_block_ids():
            changed = self._place_door(placement, selected, yaw)
        elif selected in self._bed_block_ids():
            changed = self._place_bed(placement, selected, yaw)
        else:
            changed = self.world.set_block(*placement, selected, yaw)
        if changed:
            self._remove_held_item(inventory_item)
            self._sync_inventory_ui()
            if selected == CHEST:
                # A player-placed replacement is an empty container even when
                # it occupies a deterministic village/portal chest coordinate.
                # Keep that provenance after a later explosion rewrites the
                # world's latest modification from CHEST to AIR.
                self._looted_chests.add(
                    (self.world.dimension, *placement)
                )
            summoned = (
                selected == block_catalog.WITHER_SKELETON_SKULL
                and self._try_summon_wither(placement)
            )
            if not summoned:
                self.ui.show_status(f"Placed {BLOCK_TYPES[selected].name}", 0.55)
        return changed

    def _place_portable_station(self, position: tuple[int, int, int], block_id: int, yaw: int) -> bool:
        """Move one exact carried box/frame into world ownership atomically."""
        key = (self.world.dimension, *position)
        store = self._station_store()
        if store.get(key) is not None:
            return False
        held = self.selected_item_stack
        if held is None or block_id_from_item(held.item) != block_id:
            return False
        slot = int(self.inventory.selected_hotbar_slot)
        taken = self.inventory.extract_slot(slot, 1)
        if taken is None:
            return False
        created = False
        committed = False
        try:
            if block_id == 131:
                store.get_or_create_shulker_box(key, taken)
            else:
                store.get_or_create_item_frame(key)
            created = True
            committed = bool(self.world.set_block(*position, block_id, yaw))
        except (TypeError, ValueError, RuntimeError):
            committed = created and self.world.get_block(*position) == block_id
        finally:
            if not committed:
                if created:
                    store.remove(key)
                self._restore_taken_stack(taken, slot)
        if committed:
            self._sync_inventory_ui()
            self._invalidate_item_frames()
            self.ui.show_status(f"Placed {BLOCK_TYPES[block_id].name}", .55)
        return committed

    def _try_summon_wither(self, last_skull: tuple[int, int, int]) -> bool:
        """Consume the seven ritual blocks only when the boss can be spawned."""

        from wither_ritual import find_wither_ritual

        spawn = getattr(getattr(self, "mobs", None), "spawn_wither", None)
        if not callable(spawn):
            return False
        ritual = find_wither_ritual(last_skull, self.world.get_block)
        if ritual is None:
            return False
        rotation = getattr(self.world, "get_rotation", lambda *_: 0)
        previous = tuple((*cell, self.world.get_block(*cell), rotation(*cell)) for cell in ritual.blocks)
        if not self._set_blocks_atomically(tuple((*cell, AIR, 0) for cell in ritual.blocks)):
            return False
        try:
            spawned = bool(spawn(ritual.spawn_position))
        except Exception:
            self._set_blocks_atomically(previous)
            raise
        if not spawned:
            self._set_blocks_atomically(previous)
            return False
        self.ui.show_status("The Wither has been summoned!", 3.0)
        self._force_raycast = True
        return True

    def _place_door(
        self,
        lower: tuple[int, int, int],
        selected: int,
        yaw: int,
    ) -> bool:
        x, y, z = lower
        upper = (x, y + 1, z)
        if self.world.get_block(*upper) not in (AIR, WATER, LAVA, block_catalog.FIRE):
            self.ui.show_status("No clearance above the door", 0.8)
            return False
        solid = getattr(self.world, "is_solid", None)
        support = (x, y - 1, z)
        if callable(solid) and not bool(solid(*support)):
            self.ui.show_status("The door needs solid ground", 0.8)
            return False
        upper_id = int(
            getattr(
                block_catalog,
                "OAK_DOOR_TOP",
                getattr(block_catalog, "OAK_DOOR_UPPER", selected),
            )
        )
        changed = self._set_blocks_atomically(
            ((*lower, int(selected), yaw), (*upper, upper_id, yaw))
        )
        if changed:
            state = DoorAnimationState.settled(lower, yaw)
            self._door_states[(self.world.dimension, *lower)] = state
            visual_setter = getattr(getattr(self, "door_visuals", None), "set_state", None)
            if callable(visual_setter):
                visual_setter(state)
        return changed

    def _place_bed(
        self,
        foot: tuple[int, int, int],
        selected: int,
        yaw: int,
    ) -> bool:
        solid = getattr(self.world, "is_solid", None)
        validation = validate_bed_placement(
            foot,
            yaw,
            is_replaceable=lambda cell: self.world.get_block(*cell) in (AIR, WATER, LAVA, block_catalog.FIRE),
            has_solid_support=lambda cell: (
                bool(solid(*cell))
                if callable(solid)
                else self.world.get_block(*cell) not in (AIR, WATER, LAVA, NETHER_PORTAL, block_catalog.FIRE)
            ),
        )
        if not validation.valid:
            self.ui.show_status("The bed needs two clear spaces on solid ground", 0.9)
            return False
        head_names = (
            ("VILLAGE_WHITE_BED_HEAD",)
            if selected == getattr(block_catalog, "VILLAGE_WHITE_BED", None)
            else ("VILLAGE_YELLOW_BED_HEAD",)
            if selected == getattr(block_catalog, "VILLAGE_YELLOW_BED", None)
            else ("BED_HEAD", "RED_BED_HEAD")
        )
        head_id = next(
            (
                int(value)
                for name in head_names
                if isinstance((value := getattr(block_catalog, name, None)), int)
            ),
            int(selected),
        )
        placement = validation.placement
        if self.player.intersects_block(placement.head):
            self.ui.show_status("You are standing here", 0.8)
            return False
        return self._set_blocks_atomically(
            (
                (*placement.foot, int(selected), yaw),
                (*placement.head, head_id, yaw),
            )
        )

    def _place_bucket_fluid(
        self,
        placement: tuple[int, int, int],
        fluid: int,
    ) -> bool:
        bucket = "water_bucket" if int(fluid) == WATER else "lava_bucket"
        if not self.inventory.has(bucket):
            return False
        placer = getattr(self.world, "place_fluid_source", None)
        if fluid == WATER and self.world.dimension == "nether":
            changed = False
        else:
            changed = (
                bool(placer(*placement, fluid))
                if callable(placer)
                else bool(self.world.set_block(*placement, fluid, 0))
            )
        if not changed:
            if fluid == WATER and self.world.dimension == "nether":
                # Target AIR was validated by _place_selected_block.  Vanilla
                # consumes the water placement, returns the empty bucket, and
                # creates no source in the Nether.
                self._remove_held_item(bucket)
                self.inventory.add("empty_bucket")
                self._sync_inventory_ui()
                self.ui.show_status("The water evaporated in the Nether", 1.2)
                return True
            self.ui.show_status("Cannot pour liquid here", 0.9)
            return False
        self._remove_held_item(bucket)
        self.inventory.add("empty_bucket")
        self._sync_inventory_ui()
        self.ui.show_status(
            f"Poured {BLOCK_TYPES[fluid].name}. Bucket emptied.",
            0.9,
        )
        return True
