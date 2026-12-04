"""Minecraft-like survival HUD, inventory/crafting screen, and diagnostics."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Literal, Mapping, Sequence

from ursina import (
    Entity as UrsinaEntity,
    Text as UrsinaText,
    Texture,
    camera,
    color,
    held_keys,
    mouse,
    time,
    window,
)

from block_types import BLOCK_TYPES
from loot import (
    ARMOR_SLOTS,
    ITEM_DEFINITIONS,
    ITEM_DISPLAY_NAMES,
    CraftingRecipe,
    ItemStack,
    PlayerInventory,
    block_id_from_item,
    consume_crafting_grid,
    crafting_result,
    furnace_fuel_seconds,
    furnace_recipe_for_input,
    item_display_name,
    item_stack_limit,
    placement_item_key,
    recipe_ingredients_text,
)
from furnace import FurnaceState
from stations import ChestState
import settings as game_settings
from settings import (
    CURSOR_PATH, DEBUG_UPDATE_INTERVAL, HEART_EMPTY_PATH, HEART_FULL_PATH,
    HEART_HALF_PATH, PROFILE, SHOW_DEBUG_TEXT,
)


def _install_glsl120_unlit_shader() -> object | None:
    """Install a GLSL-120 unlit shader for every camera.ui entity."""

    try:
        import ursina.entity as ursina_entity
        from ursina import Shader, Vec2, camera
    except (ImportError, AttributeError):
        return None

    shader = Shader(
        name="voxel_ui_unlit_shader_glsl120",
        language=Shader.GLSL,
        vertex=r"""
#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
attribute vec4 p3d_Color;
uniform vec2 texture_scale;
uniform vec2 texture_offset;
varying vec2 v_uv;
varying vec4 v_color;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_uv = (p3d_MultiTexCoord0 * texture_scale) + texture_offset;
    v_color = p3d_Color;
}
""",
        fragment=r"""
#version 120
uniform sampler2D p3d_Texture0;
uniform vec4 p3d_ColorScale;
varying vec2 v_uv;
varying vec4 v_color;
void main() {
    gl_FragColor = texture2D(p3d_Texture0, v_uv) * p3d_ColorScale * v_color;
}
""",
        default_input={
            "texture_scale": Vec2(1, 1),
            "texture_offset": Vec2(0, 0),
        },
    )
    # Entity.shader_setter selects this module global whenever an entity is a
    # descendant of camera.ui. World entities keep their fog-aware default.
    ursina_entity.unlit_shader = shader
    # Ursina creates these two UI roots during package import, before GameUI
    # exists, and binds its mixed GLSL-130/140 shader directly to them.  Replace
    # only those already-created roots before Ursina opens the window; leaving
    # either one unchanged produces a driver compile error on the GL 2.1 path.
    for root_name in ("ui", "overlay"):
        root = getattr(camera, root_name, None)
        if root is None:
            continue
        try:
            root.shader = shader
        except Exception:
            # Graphics-free stubs may expose lightweight camera placeholders.
            pass
    return shader


def _install_glsl120_text_shader() -> object | None:
    """Use an SDF text shader compatible with the project's GL 2.1 target.

    Ursina 8.2 mixes ``#version 130`` and ``#version 140`` in its bundled text
    shader. Cocoa's compatibility context (and the Raspberry Pi profile) can
    render the rest of this project at GLSL 1.20, but rejects those two stages
    before falling back to unshaded text. Porting the same SDF calculation to
    1.20 keeps text deterministic and avoids a shader failure whenever the UI
    is constructed. Graphics-free test stubs deliberately skip installation.
    """

    try:
        import ursina.text as ursina_text
        from ursina import Shader, Vec2
    except (ImportError, AttributeError):
        return None

    shader = Shader(
        name="voxel_text_shader_glsl120",
        language=Shader.GLSL,
        vertex=r"""
#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
attribute vec4 p3d_Color;
varying vec2 v_uv;
varying vec4 v_color;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_uv = p3d_MultiTexCoord0;
    v_color = p3d_Color;
}
""",
        fragment=r"""
#version 120
uniform sampler2D p3d_Texture0;
uniform vec4 outline_color;
uniform vec2 outline_offset;
uniform float outline_power;
varying vec2 v_uv;
varying vec4 v_color;
void main() {
    float distance_value = texture2D(p3d_Texture0, v_uv).a;
    vec2 edge = vec2(
        0.5 - fwidth(distance_value),
        0.5 + fwidth(distance_value)
    );
    float alpha = smoothstep(edge.x, edge.y, distance_value);
    float sample_scale = 0.354;
    vec2 delta_uv = sample_scale * (dFdx(v_uv) + dFdy(v_uv));
    vec4 sample_box = vec4(v_uv - delta_uv, v_uv + delta_uv);
    alpha += 0.5 * (
        smoothstep(edge.x, edge.y, texture2D(p3d_Texture0, sample_box.xy).a)
        + smoothstep(edge.x, edge.y, texture2D(p3d_Texture0, sample_box.zw).a)
        + smoothstep(edge.x, edge.y, texture2D(p3d_Texture0, sample_box.xw).a)
        + smoothstep(edge.x, edge.y, texture2D(p3d_Texture0, sample_box.zy).a)
    );
    alpha /= 3.0;
    float outline = pow(
        texture2D(p3d_Texture0, v_uv - outline_offset).a,
        outline_power
    );
    gl_FragColor = mix(
        vec4(v_color.rgb, outline_color.a * outline),
        v_color,
        alpha
    );
}
""",
        default_input={
            "outline_color": color.white,
            "outline_offset": Vec2(10, 10),
            "outline_power": 1.0,
        },
    )
    ursina_text.text_shader = shader
    return shader


_GLSL120_UI_SHADER = _install_glsl120_unlit_shader()
_GLSL120_TEXT_SHADER = _install_glsl120_text_shader()


class Entity(UrsinaEntity):
    """UI-local entity that explicitly opts into the GL 2.1-safe shader.

    Ursina's automatic camera.ui shader substitution happens before a freshly
    constructed entity has a useful current shader, so relying on that path can
    still compile the bundled mixed-version shader once.  Every Entity created
    in this module is a UI entity; selecting the compatible shader explicitly
    avoids that transient failure without changing shaders used by the world.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        if _GLSL120_UI_SHADER is not None:
            kwargs.setdefault("shader", _GLSL120_UI_SHADER)
        super().__init__(*args, **kwargs)


class Text(UrsinaText):
    """Construct Ursina text without first compiling its incompatible default."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        if _GLSL120_UI_SHADER is None:
            super().__init__(*args, **kwargs)
            return
        original_default = UrsinaEntity.default_shader
        UrsinaEntity.default_shader = _GLSL120_UI_SHADER
        try:
            super().__init__(*args, **kwargs)
        finally:
            UrsinaEntity.default_shader = original_default


if TYPE_CHECKING:
    from atmosphere import AtmosphereManager
    from mobs import MobManager
    from player_controller import VoxelPlayer
    from world import VoxelWorld


SlotKind = Literal["inventory", "equipment", "crafting", "output", "chest", "trade", "trade_input", "trade_output", "trade_scroll"]
MouseButton = Literal["left", "right"]


@dataclass(frozen=True, slots=True)
class SlotTarget:
    """Stable, renderer-independent identity for one interactive UI slot."""

    kind: SlotKind
    index: int = -1
    armor_slot: str = ""

    def __post_init__(self) -> None:
        if self.kind == "equipment":
            if self.armor_slot not in ARMOR_SLOTS:
                raise ValueError(f"Unknown armor slot: {self.armor_slot}")
        elif self.index < 0:
            raise ValueError(f"{self.kind} targets require a nonnegative index")


@dataclass(frozen=True, slots=True)
class DurabilityBarState:
    """Pure presentation state for a Minecraft-style durability bar."""

    visible: bool
    fraction: float
    rgb: tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class RespawnDestination:
    """A death destination which retains the bed's owning dimension."""

    dimension: str
    position: tuple[float, float, float]
    uses_bed: bool


def durability_bar_state(stack: ItemStack | None) -> DurabilityBarState:
    """Return the visibility, width and colour of a stack's durability bar."""

    if stack is None or not stack.damageable:
        return DurabilityBarState(False, 1.0, (0, 255, 0))
    fraction = max(0.0, min(1.0, float(stack.durability_fraction)))
    # Minecraft moves continuously from red through yellow to green.  Keeping
    # this pure makes the result testable without opening an Ursina window.
    red = round(255.0 * (1.0 - fraction))
    green = round(255.0 * fraction)
    return DurabilityBarState(True, fraction, (red, green, 0))


@dataclass(slots=True)
class _SlotWidget:
    target: SlotTarget
    frame: Entity
    highlight: Entity
    icon: Entity
    fallback_text: Text
    count_text: Text
    durability_back: Entity
    durability_fill: Entity
    scale: float
    empty_texture: Texture | None = None
    stack: ItemStack | None = None


SlotActionHandler = Callable[
    [SlotTarget, MouseButton, bool, ItemStack | None], ItemStack | None
]
CraftingAccessProvider = Callable[[], bool]
TransientStackHandler = Callable[[ItemStack], object]


class GameUI(Entity):
    """One small UI entity; text is updated only when its data actually changes."""

    MAX_HEALTH = 20
    _DEFAULT_UI_ASPECT_RATIO = 16.0 / 9.0
    _HEALTH_TEXT_LEFT_MARGIN = 0.029
    _FIRST_HEART_LEFT_MARGIN = 0.147
    _HEART_SPACING = 0.035
    INVENTORY_PAGE_SIZE = 16
    INVENTORY_SLOT_COUNT = 36
    HOTBAR_SLOT_COUNT = 9
    # The inventory textures are padded to a power-of-two 256 px
    # canvas, but the actual inventory GUI occupies only its top-left
    # 176 x 166 px.  All modal geometry is derived from this one pixel grid so
    # the background, hit targets and item sprites cannot drift apart.
    _GUI_TEXTURE_PIXELS = 256
    _GUI_WIDTH_PIXELS = 176
    _GUI_HEIGHT_PIXELS = 166
    _GUI_PIXEL = 0.003
    _GUI_PANEL_X = 0.0
    _GUI_PANEL_Y = 0.02
    _SLOT_PIXELS = 18
    _ITEM_PIXELS = 16
    _SLOT_SPACING = _SLOT_PIXELS * _GUI_PIXEL
    _SLOT_HIT_HALF_EXTENT = 0.025
    _HOTBAR_Y = -0.456
    _MODAL_LAYER_Z = -2.0
    _PANEL_Z = 0.30
    _SLOT_FRAME_Z = 0.18
    _SLOT_HIGHLIGHT_Z = 0.13
    _SLOT_ICON_Z = 0.06
    _SLOT_DURABILITY_BACK_Z = 0.02
    _SLOT_DURABILITY_FILL_Z = 0.00
    _SLOT_TEXT_Z = -0.03
    _CURSOR_Z_OFFSET = -0.32

    def __init__(self, world: VoxelWorld, player: VoxelPlayer) -> None:
        super().__init__(parent=camera.ui, name="game_ui", model=None)
        self.world = world
        self.player = player
        self.mob_manager: MobManager | None = None
        self.atmosphere: AtmosphereManager | None = None
        self._health = int(getattr(player, "health", self.MAX_HEALTH))
        self.health = self._health
        if not hasattr(player, "max_health"):
            try:
                player.max_health = self.MAX_HEALTH
            except Exception:
                pass
        self._debug_elapsed = 0.0
        self._status_remaining = 0.0
        self._loot_remaining = 0.0
        self._last_debug_text = ""
        self._debug_enabled = bool(SHOW_DEBUG_TEXT)
        self._help_requested = False
        self._intro_shown = False
        self._inventory_open = False
        self._crafting_table_mode = False
        self._furnace_mode = False
        self._furnace = FurnaceState()
        self._furnace_persistent = False
        self._chest: ChestState | None = None
        self._chest_title = "Chest"
        self._chest_access_provider: CraftingAccessProvider | None = None
        self._inventory_counts: dict[str, int] = {}
        self._inventory_page = 0
        self._inventory_page_count = 1
        self._displayed_health: int | None = None
        self._hud_aspect_ratio: float | None = None
        self._inventory_model: PlayerInventory | None = None
        self._inventory_revision = -1
        self._cursor_stack: ItemStack | None = None
        self._mobile_pointer: tuple[float, float] | None = None
        self._slot_action_handler: SlotActionHandler | None = None
        self._crafting_access_provider: CraftingAccessProvider | None = None
        self._furnace_access_provider: CraftingAccessProvider | None = None
        self._transient_stack_handler: TransientStackHandler | None = None
        self._pending_transient_stacks: list[ItemStack] = []
        self._drag_targets: list[SlotTarget] = []
        self._drag_mode: Literal["even", "one"] = "even"
        self._pointer_drag_button: MouseButton | None = None
        self._crafting_width = 2
        self._crafting_height = 2
        self._crafting_grid: list[ItemStack | None] = [None] * 4
        self._crafting_output: ItemStack | None = None
        self._selected_recipe: CraftingRecipe | None = None
        self._trade_open = False
        self._trade_price_level = 0
        self._trade_profile: object | None = None
        self._trade_offers: tuple[object, ...] = ()
        self._trade_uses: object = {}
        self._trade_callback: Callable[[object], object] | None = None
        self._trade_preview_callback: Callable[..., object] | None = None
        self._trade_inputs: list[ItemStack | None] = [None, None]
        self._trade_selected_index = -1
        self._trade_scroll = 0
        self._trade_preview: dict[str, object] = {}
        self._trade_committing = False
        self._trade_rejection: tuple[str, str, bool] | None = None
        self._respawn_position: tuple[float, float, float] | None = None
        self._respawn_dimension: str | None = None
        self._respawn_provider: Callable[[], object] | None = None
        self._respawn_bed_requested = False
        self._player_projectile_cleanup: Callable[[], object] | None = None
        self._item_break_handler: Callable[[str], None] | None = None
        self._fire_active = False
        self._fire_remaining = 0.0
        self._fire_elapsed = 0.0
        self._fire_frame = 0
        self._fire_texture_cache: dict[Path, Texture] = {}
        self._entity_slot_targets: dict[int, SlotTarget] = {}

        for required in (CURSOR_PATH, HEART_FULL_PATH, HEART_HALF_PATH, HEART_EMPTY_PATH):
            if not required.is_file():
                raise FileNotFoundError(f"Missing UI texture: {required}")
        self.cursor_texture = Texture(str(CURSOR_PATH), filtering="nearest")
        self.heart_textures = {
            "full": Texture(str(HEART_FULL_PATH), filtering="nearest"),
            "half": Texture(str(HEART_HALF_PATH), filtering="nearest"),
            "empty": Texture(str(HEART_EMPTY_PATH), filtering="nearest"),
        }
        configured_item_paths = getattr(game_settings, "ITEM_TEXTURE_PATHS", {})
        self.item_textures: dict[str, Texture] = {}
        for item, configured_path in configured_item_paths.items():
            path = Path(configured_path)
            if item in ITEM_DISPLAY_NAMES and path.is_file():
                self.item_textures[item] = Texture(str(path), filtering="nearest")
        from item_visuals import BLOCK_ITEM_SPRITE_KEYS
        for block_id, sprite_key in BLOCK_ITEM_SPRITE_KEYS.items():
            path = configured_item_paths.get(sprite_key)
            if path is not None and Path(path).is_file():
                self.item_textures[f"block:{block_id}"] = Texture(str(path), filtering="nearest")
        # A wall banner spans several packed atlas tiles; showing the first
        # tile alone loses its distinctive End City pattern in the hotbar.
        from block_types import MAGENTA_WALL_BANNER
        from end_city_decor_models import END_CITY_BANNER_ICON_FILE, end_city_banner_icon
        if game_settings.ATLAS_PATH.is_file():
            if sys.platform == "emscripten":
                banner_icon_path = game_settings.TEXTURE_DIR / END_CITY_BANNER_ICON_FILE
                banner_texture = Texture(str(banner_icon_path), filtering="nearest")
            else:
                from PIL import Image
                with Image.open(game_settings.ATLAS_PATH) as atlas:
                    banner_icon = end_city_banner_icon(atlas.convert("RGBA"))
                banner_texture = Texture(banner_icon, filtering="nearest")
            self.item_textures[f"block:{MAGENTA_WALL_BANNER}"] = banner_texture
        self.gui_textures: dict[str, Texture] = {}
        for name, configured_path in getattr(game_settings, "GUI_TEXTURE_PATHS", {}).items():
            path = Path(configured_path)
            if path.is_file():
                self.gui_textures[str(name)] = Texture(str(path), filtering="nearest")
        self.armor_hud_textures: dict[str, Texture] = {}
        for name, configured_path in getattr(game_settings, "ARMOR_HUD_PATHS", {}).items():
            path = Path(configured_path)
            if path.is_file():
                self.armor_hud_textures[str(name)] = Texture(
                    str(path), filtering="nearest"
                )
        atlas_path = Path(getattr(game_settings, "ATLAS_PATH", ""))
        self.block_atlas_texture = (
            Texture(str(atlas_path), filtering="nearest") if atlas_path.is_file() else None
        )
        player_skin_path = Path(
            getattr(game_settings, "PLAYER_HAND_TEXTURE_PATH", "")
        )
        self.player_skin_texture = (
            Texture(str(player_skin_path), filtering="nearest")
            if player_skin_path.is_file()
            else None
        )
        self.crosshair = Entity(
            parent=self,
            name="rpi_edition_crosshair",
            model="quad",
            texture=self.cursor_texture,
            scale=(0.030, 0.030),
            color=color.rgba32(255, 255, 255, 255),
            position=(0, 0),
        )
        self.target_text = Text(
            parent=self,
            text="",
            origin=(0, 0),
            position=(0, -0.045),
            scale=0.66,
            color=color.rgba32(255, 255, 255, 220),
        )
        self.hotbar_text = Text(
            parent=self,
            text="",
            origin=(0, -0.5),
            position=(0, -0.465),
            scale=0.72,
            color=color.rgba32(255, 255, 255, 240),
        )
        self.selected_text = Text(
            parent=self,
            text="",
            origin=(0, -0.5),
            position=(0, -0.405),
            scale=0.72,
            color=color.rgba32(255, 238, 164, 240),
        )
        self.hotbar_widgets: list[_SlotWidget] = []
        for index, (x, y) in enumerate(self._hotbar_slot_positions()):
            self.hotbar_widgets.append(
                self._create_slot_widget(
                    SlotTarget("inventory", index=index),
                    (x, y),
                    scale=0.052,
                    visible=True,
                    name=f"hotbar_slot_{index}",
                )
            )
        # The old text remains populated for compatibility/accessibility, but
        # the textured slots are the visible HUD representation.
        self.hotbar_text.enabled = False
        self.health_text = Text(
            parent=self,
            text="",
            origin=(-0.5, -0.5),
            position=(-0.86, -0.445),
            scale=0.74,
            color=color.rgba32(255, 255, 255, 235),
        )
        self.heart_icons: list[Entity] = []
        for index in range(10):
            self.heart_icons.append(
                Entity(
                    parent=self, model="quad", texture=self.heart_textures["empty"],
                    position=(-0.742 + index * 0.035, -0.456),
                    scale=(0.032, 0.032), collider=None,
                    color=color.rgba32(255, 255, 255, 255),
                )
            )
        self.armor_icons: list[Entity] = []
        for index in range(10):
            self.armor_icons.append(
                Entity(
                    parent=self,
                    name=f"armor_hud_icon_{index}",
                    model="quad",
                    texture=self.armor_hud_textures.get("empty"),
                    position=(-0.742 + index * 0.035, -0.418),
                    scale=(0.032, 0.032),
                    collider=None,
                    color=color.rgba32(255, 255, 255, 255),
                    enabled=False,
                )
            )
        self.armor_text = Text(
            parent=self,
            text="",
            origin=(-0.5, -0.5),
            position=(-0.86, -0.407),
            scale=0.64,
            color=color.rgba32(220, 235, 255, 235),
            enabled=False,
        )
        self.tool_icon = Entity(
            parent=self,
            name="flint_and_steel_tool_icon",
            model="quad",
            texture=self.item_textures.get("flint_and_steel"),
            position=(0.715, -0.448),
            scale=(0.044, 0.044),
            collider=None,
            color=color.rgba32(255, 255, 255, 255),
            enabled=False,
        )
        self.tool_text = Text(
            parent=self,
            text="",
            origin=(-0.5, -0.5),
            position=(0.744, -0.445),
            scale=0.67,
            color=color.rgba32(255, 238, 164, 245),
            enabled=False,
        )
        self.status_text = Text(
            parent=self,
            text="",
            origin=(0, 0),
            position=(0, 0.17),
            scale=0.78,
            color=color.rgba32(255, 255, 255, 0),
        )
        self.modal_status_text = Text(
            parent=self,
            name="modal_action_status",
            text="",
            origin=(0, 0),
            position=(0, -0.315, -3.0),
            scale=0.68,
            color=color.rgba32(255, 244, 188, 0),
            enabled=False,
        )
        self.loading_text = Text(
            parent=self,
            text="Loading world …",
            origin=(0, 0),
            position=(0, -0.11),
            scale=0.9,
            color=color.rgba32(255, 255, 255, 220),
        )
        self.loot_panel = Entity(
            parent=self,
            name="chest_loot_panel",
            model="quad",
            position=(0, 0.18),
            scale=(0.62, 0.18),
            collider=None,
            color=color.rgba32(22, 20, 18, 225),
            enabled=False,
        )
        self.loot_title = Text(
            parent=self,
            text="",
            origin=(0, 0),
            position=(0, 0.225),
            scale=0.73,
            color=color.rgba32(255, 244, 204, 245),
            enabled=False,
        )
        self.loot_icons: list[Entity] = []
        self.loot_counts: list[Text] = []
        for index in range(6):
            x = -0.205 + index * 0.082
            self.loot_icons.append(
                Entity(
                    parent=self,
                    name=f"chest_loot_icon_{index}",
                    model="quad",
                    texture=None,
                    position=(x, 0.165),
                    scale=(0.052, 0.052),
                    collider=None,
                    color=color.rgba32(255, 255, 255, 255),
                    enabled=False,
                )
            )
            self.loot_counts.append(
                Text(
                    parent=self,
                    text="",
                    origin=(-0.5, -0.5),
                    position=(x + 0.020, 0.139),
                    scale=0.62,
                    color=color.rgba32(255, 255, 255, 245),
                    enabled=False,
                )
            )
        self.inventory_layer = Entity(
            parent=self,
            name="inventory_modal_layer",
            model=None,
            position=(0.0, 0.0, self._MODAL_LAYER_Z),
            enabled=False,
        )
        self.inventory_scrim = Entity(
            parent=self.inventory_layer,
            name="inventory_world_scrim",
            model="quad",
            position=(0.0, 0.0, self._PANEL_Z + 0.10),
            scale=(4.0, 1.2),
            collider=None,
            color=color.rgba32(0, 0, 0, 92),
            enabled=True,
        )
        self.inventory_panel = Entity(
            parent=self.inventory_layer,
            name="survival_inventory_panel",
            model="quad",
            texture=self.gui_textures.get("inventory"),
            position=(self._GUI_PANEL_X, self._GUI_PANEL_Y, self._PANEL_Z),
            scale=self._inventory_panel_scale(),
            collider=None,
            color=(
                color.rgba32(255, 255, 255, 255)
                if self.gui_textures.get("inventory") is not None
                else color.rgba32(24, 24, 24, 242)
            ),
            enabled=False,
        )
        texture_scale, texture_offset = self._inventory_texture_window()
        self.inventory_panel.texture_scale = texture_scale
        self.inventory_panel.texture_offset = texture_offset
        preview_center = self._gui_rect_center(27, 9, 47, 68)
        self.player_preview_background = Entity(
            parent=self.inventory_layer,
            name="inventory_player_preview_background",
            model="quad",
            position=(*preview_center, 0.22),
            scale=(47 * self._GUI_PIXEL, 68 * self._GUI_PIXEL),
            collider=None,
            color=color.rgba32(34, 45, 54, 255),
            enabled=False,
        )
        self.player_preview_parts: list[Entity] = []
        # Sample the avatar's own 64 x 64 skin for the paper doll and arm.
        # Each pair maps a skin rectangle to its screen rectangle.
        preview_parts = (
            ("head", (8, 8, 8, 8), (42.5, 10, 16, 16)),
            ("body", (20, 20, 8, 12), (42.5, 26, 16, 24)),
            ("right_arm", (44, 20, 4, 12), (34.5, 26, 8, 24)),
            ("left_arm", (36, 52, 4, 12), (58.5, 26, 8, 24)),
            ("right_leg", (4, 20, 4, 12), (42.5, 50, 8, 24)),
            ("left_leg", (20, 52, 4, 12), (50.5, 50, 8, 24)),
        )
        for name, source, target in preview_parts:
            left, top, width, height = target
            part = Entity(
                parent=self.inventory_layer,
                name=f"inventory_player_preview_{name}",
                model="quad",
                texture=self.player_skin_texture,
                position=(*self._gui_rect_center(left, top, width, height), 0.04),
                scale=(width * self._GUI_PIXEL, height * self._GUI_PIXEL),
                collider=None,
                color=color.rgba32(255, 255, 255, 255),
                enabled=False,
            )
            part.texture_scale, part.texture_offset = self._skin_texture_region(*source)
            self.player_preview_parts.append(part)
        from player_armor_visuals import PlayerArmorPreview
        self.player_armor_preview = PlayerArmorPreview(
            Entity,
            parent=self.inventory_layer,
            pixel_scale=self._GUI_PIXEL,
            rect_center=self._gui_rect_center,
        )
        self.player_armor_preview_parts = self.player_armor_preview.parts
        self.inventory_title = Text(
            parent=self.inventory_layer,
            text="Inventory",
            origin=(-0.5, 0.5),
            position=(-0.244, 0.055, 0.02),
            scale=0.62,
            color=color.rgba32(62, 62, 62, 255),
            enabled=False,
        )
        self.inventory_items_text = Text(
            parent=self.inventory_layer,
            text="",
            origin=(-0.5, 0.5),
            position=(-0.244, 0.222, 0.02),
            scale=0.65,
            color=color.rgba32(232, 232, 232, 245),
            enabled=False,
        )
        self.recipe_title = Text(
            parent=self.inventory_layer,
            text="Recipe",
            origin=(-0.5, 0.5),
            position=(0.025, 0.251, 0.02),
            scale=0.64,
            color=color.rgba32(62, 62, 62, 255),
            enabled=False,
        )
        self.recipe_text = Text(
            parent=self.inventory_layer,
            text="",
            origin=(0, 0),
            # Keep the live recipe guide above the native panel so it cannot
            # cover item/crafting slots while a real inventory is bound.
            position=(0.0, 0.315, 0.02),
            scale=0.56,
            color=color.rgba32(232, 232, 232, 245),
            enabled=False,
        )
        self.inventory_hint = Text(
            parent=self.inventory_layer,
            text=(
                "Left-click to pick up or swap  ·  Right-click to split or place one  ·  "
                "Shift-click to move  ·  Drag to distribute  ·  E to close"
            ),
            origin=(0, 0),
            position=(0, -0.255, 0.02),
            scale=0.62,
            color=color.rgba32(190, 190, 190, 245),
            enabled=False,
        )
        self.inventory_widgets: list[_SlotWidget] = []
        for index, position in enumerate(self._inventory_slot_positions()):
            self.inventory_widgets.append(
                self._create_slot_widget(
                    SlotTarget("inventory", index=index),
                    position,
                    scale=self._SLOT_SPACING,
                    visible=False,
                    name=f"inventory_slot_{index}",
                    show_frame=False,
                    parent=self.inventory_layer,
                )
            )
        self.equipment_widgets: dict[str, _SlotWidget] = {}
        armor_texture_names = {
            "head": "armor_slot_helmet",
            "chest": "armor_slot_chestplate",
            "legs": "armor_slot_leggings",
            "feet": "armor_slot_boots",
        }
        for armor_slot, position in self._equipment_slot_positions().items():
            widget = self._create_slot_widget(
                SlotTarget("equipment", armor_slot=armor_slot),
                position,
                scale=self._SLOT_SPACING,
                visible=False,
                name=f"equipment_slot_{armor_slot}",
                show_frame=False,
                parent=self.inventory_layer,
            )
            widget.empty_texture = self.gui_textures.get(
                armor_texture_names[armor_slot]
            )
            self.equipment_widgets[armor_slot] = widget
        self.crafting_widgets: list[_SlotWidget] = []
        self.chest_widgets = [
            self._create_slot_widget(
                SlotTarget("chest", index=index), position,
                scale=self._SLOT_SPACING, visible=False,
                name=f"chest_slot_{index}", show_frame=False,
                parent=self.inventory_layer,
            )
            for index, position in enumerate(self._chest_slot_positions())
        ]
        for index, position in enumerate(self._crafting_slot_positions(3, 3)):
            self.crafting_widgets.append(
                self._create_slot_widget(
                    SlotTarget("crafting", index=index),
                    position,
                    scale=self._SLOT_SPACING,
                    visible=False,
                    name=f"crafting_slot_{index}",
                    show_frame=False,
                    parent=self.inventory_layer,
                )
            )
        self.crafting_output_widget = self._create_slot_widget(
            SlotTarget("output", index=0),
            self._crafting_output_position(False),
            scale=self._SLOT_SPACING,
            visible=False,
            name="crafting_output_slot",
            show_frame=False,
            parent=self.inventory_layer,
        )
        self.crafting_arrow = Text(
            parent=self.inventory_layer,
            text="->",
            origin=(0, 0),
            position=(*self._crafting_arrow_position(False), 0.02),
            scale=1.2,
            color=color.rgba32(75, 75, 75, 255),
            enabled=False,
        )
        self.furnace_flame = Entity(
            parent=self.inventory_layer, name="furnace_flame", model="quad",
            texture=self.gui_textures.get("furnace_lit_progress"),
            position=(*self._gui_rect_center(56, 36, 14, 14), 0.04),
            scale=(14 * self._GUI_PIXEL, 14 * self._GUI_PIXEL),
            collider=None, enabled=False,
        )
        self.furnace_progress = Entity(
            parent=self.inventory_layer, name="furnace_progress", model="quad",
            texture=self.gui_textures.get("furnace_burn_progress"),
            position=(*self._gui_rect_center(79, 34, 24, 16), 0.04),
            scale=(24 * self._GUI_PIXEL, 16 * self._GUI_PIXEL),
            collider=None, enabled=False,
        )
        self.cursor_widget = self._create_slot_widget(
            SlotTarget("output", index=1),
            (0.0, 0.0),
            scale=0.046,
            visible=False,
            name="inventory_cursor_stack",
            show_frame=False,
            interactive=False,
            parent=self.inventory_layer,
            z_offset=self._CURSOR_Z_OFFSET,
        )
        self.help_text = Text(
            parent=self,
            text=(
                "WASD to move  |  Control/Option to sprint  |  Shift to sneak or dive\n"
                "Stairs climb automatically  |  Space then W to climb ladders  |  Hold C to zoom\n"
                "Hold left-click to mine or attack  |  Right-click to place, use or ignite TNT\n"
                "Right-click an Ender Pearl to throw it and teleport on impact\n"
                "Hold right-click to draw a bow and release to shoot an arrow\n"
                "Right-click to trade or use a station  |  Shift + right-click to place on a bed or collect a fluid\n"
                "1–9 or mouse wheel to select a slot  |  E for inventory  |  R to eat\n"
                "Ctrl+Shift+F for spawn  |  F1 for help  |  F3 for debug  |  F4 for time  |  F5 to save  |  F6 for view distance"
            ),
            origin=(0, 0),
            position=(0, 0.34),
            scale=0.64,
            color=color.rgba32(255, 255, 255, 225),
            enabled=False,
        )
        self.trade_layer = Entity(
            parent=self, name="villager_trade_layer", model=None,
            position=(0, 0, self._MODAL_LAYER_Z), enabled=False,
        )
        self.trade_panel = Entity(
            parent=self.trade_layer,
            name="villager_trade_panel",
            model="quad",
            texture=self.gui_textures.get("villager"),
            position=(self._GUI_PANEL_X, self._GUI_PANEL_Y, self._PANEL_Z),
            scale=(276 * self._GUI_PIXEL, 166 * self._GUI_PIXEL),
            collider=None,
            color=(
                color.rgba32(255, 255, 255, 255)
                if self.gui_textures.get("villager") is not None
                else color.rgba32(47, 42, 36, 246)
            ),
            enabled=False,
        )
        self.trade_panel.texture_scale = (276 / 512, 166 / 256)
        self.trade_panel.texture_offset = (0, 90 / 256)
        self.trade_title = Text(
            parent=self.trade_layer,
            text="Villager",
            origin=(0, 0.5),
            position=(*self._trade_rect_center(187, 6, 0, 0), 0.02),
            scale=0.64,
            color=color.rgba32(62, 62, 62, 255),
            enabled=False,
        )
        self.trade_hint = Text(
            parent=self.trade_layer,
            text="Select an offer · Collect the result · Shift-click to move to inventory · E to close",
            origin=(0, 0),
            position=(0, -0.267, 0.02),
            scale=0.62,
            color=color.rgba32(236, 226, 202, 245),
            enabled=False,
        )
        self.trade_list_title = Text(
            parent=self.trade_layer, text="Trades", origin=(0, 0.5),
            position=(*self._trade_rect_center(53, 6, 0, 0), 0.02),
            scale=0.64, color=color.rgba32(62, 62, 62, 255), enabled=False,
        )
        self.trade_inventory_title = Text(
            parent=self.trade_layer, text="Inventory", origin=(-0.5, 0.5),
            position=(*self._trade_rect_center(107, 72, 0, 0), 0.02),
            scale=0.62, color=color.rgba32(62, 62, 62, 255), enabled=False,
        )
        self.trade_detail = Text(
            parent=self.trade_layer, text="", origin=(0, 0),
            position=(0, 0.301, 0.02), scale=0.66,
            color=color.rgba32(245, 245, 245, 255), enabled=False,
        )
        self.trade_stock = Text(
            parent=self.trade_layer, text="", origin=(0, 0),
            position=(*self._trade_rect_center(186, 63, 0, 0), 0.02), scale=0.55,
            color=color.rgba32(62, 62, 62, 255), enabled=False,
        )
        self.trade_unavailable = Entity(
            parent=self.trade_layer, name="trade_out_of_stock", model="quad",
            texture=self.gui_textures.get("merchant_out_of_stock"),
            position=(*self._trade_rect_center(182, 35, 28, 21), 0.04),
            scale=(28 * self._GUI_PIXEL, 21 * self._GUI_PIXEL),
            collider=None, enabled=False,
        )
        self.trade_scrollbar = Entity(
            parent=self.trade_layer, name="trade_scrollbar", model="quad",
            texture=self.gui_textures.get("merchant_scrollbar_disabled"),
            position=(*self._trade_rect_center(94, 18, 6, 27), 0.04),
            scale=(6 * self._GUI_PIXEL, 27 * self._GUI_PIXEL), collider="box", enabled=False,
        )
        self.trade_scrollbar.slot_target = SlotTarget("trade_scroll", 0)
        self.trade_rows: list[Entity] = []
        self.trade_texts: list[Text] = []
        self.trade_offer_widgets: list[tuple[_SlotWidget, ...]] = []
        self.trade_offer_arrows: list[Entity] = []
        for index in range(7):
            row = Entity(
                parent=self.trade_layer,
                name=f"villager_trade_{index}",
                model="quad",
                texture=self.gui_textures.get("merchant_offer"),
                position=(*self._trade_rect_center(5, 18 + index * 20, 88, 20), 0.18),
                scale=(88 * self._GUI_PIXEL, 20 * self._GUI_PIXEL),
                collider="box",
                color=color.rgba32(255, 255, 255, 255),
                enabled=False,
            )
            row.slot_target = SlotTarget("trade", index=index)
            self._entity_slot_targets[id(row)] = row.slot_target
            label = Text(
                parent=self.trade_layer,
                text="",
                origin=(-0.5, 0),
                position=(*self._trade_rect_center(5, 18 + index * 20, 88, 20), 0.02),
                scale=0.5,
                color=color.rgba32(255, 255, 255, 250),
                enabled=False,
            )
            self.trade_rows.append(row)
            self.trade_texts.append(label)
            offer_widgets = []
            for column, left in enumerate((10, 40, 73)):
                widget = self._create_slot_widget(
                    SlotTarget("trade", index=index),
                    self._trade_rect_center(left, 19 + index * 20, 16, 16),
                    scale=self._SLOT_SPACING, visible=False,
                    name=f"trade_offer_{index}_{column}", show_frame=False,
                    interactive=False, parent=self.trade_layer,
                )
                offer_widgets.append(widget)
            self.trade_offer_widgets.append(tuple(offer_widgets))
            self.trade_offer_arrows.append(Entity(
                parent=self.trade_layer, name=f"trade_offer_arrow_{index}", model="quad",
                texture=self.gui_textures.get("merchant_trade_arrow"),
                position=(*self._trade_rect_center(60, 22 + index * 20, 10, 9), 0.04),
                scale=(10 * self._GUI_PIXEL, 9 * self._GUI_PIXEL), collider=None, enabled=False,
            ))
        self.trade_input_widgets = [
            self._create_slot_widget(
                SlotTarget("trade_input", index=index),
                self._trade_rect_center(left, 37, 16, 16),
                scale=self._SLOT_SPACING, visible=False,
                name=f"trade_input_{index}", show_frame=False, parent=self.trade_layer,
            )
            for index, left in enumerate((136, 162))
        ]
        self.trade_output_widget = self._create_slot_widget(
            SlotTarget("trade_output", index=0), self._trade_rect_center(220, 37, 16, 16),
            scale=self._SLOT_SPACING, visible=False, name="trade_output",
            show_frame=False, parent=self.trade_layer,
        )
        fire_paths = getattr(game_settings, "FIRE_ANIMATION_TEXTURE_PATHS", {})
        self._fire_texture_paths: dict[str, tuple[Path, ...]] = {
            str(layer): tuple(Path(path) for path in paths if Path(path).is_file())
            for layer, paths in fire_paths.items()
        }
        self.fire_overlays: list[Entity] = []
        for index, layer in enumerate(("fire_0", "fire_1")):
            self.fire_overlays.append(
                Entity(
                    parent=self,
                    name=f"player_fire_overlay_{layer}",
                    model="quad",
                    texture=None,
                    position=((-.29 if index == 0 else .29), -0.36 + index * 0.025),
                    scale=(0.68, 0.34),
                    rotation=(0, 0, -4 if index == 0 else 4),
                    collider=None,
                    color=color.rgba32(255, 122, 34, 185),
                    enabled=False,
                )
            )
        self.debug_text = Text(
            parent=self,
            text="",
            origin=(-0.5, 0.5),
            position=(-0.86, 0.47),
            scale=0.66,
            color=color.rgba32(255, 255, 255, 215),
            enabled=self._debug_enabled,
        )
        self._update_hud_layout(force=True)
        self._update_crosshair_visibility()
        self._update_health_text()
        self.set_hotbar_stacks((None,) * self.HOTBAR_SLOT_COUNT, 0)
        self._refresh_crafting_output()

    @classmethod
    def _inventory_panel_scale(cls) -> tuple[float, float]:
        return (
            cls._GUI_WIDTH_PIXELS * cls._GUI_PIXEL,
            cls._GUI_HEIGHT_PIXELS * cls._GUI_PIXEL,
        )

    @classmethod
    def _trade_rect_center(cls, left: float, top: float,
                           width: float, height: float) -> tuple[float, float]:
        """Map the native merchant's 276 x 166 pixels into camera.ui."""

        return (
            cls._GUI_PANEL_X + (left + width * 0.5 - 138) * cls._GUI_PIXEL,
            cls._GUI_PANEL_Y + (83 - top - height * 0.5) * cls._GUI_PIXEL,
        )

    @classmethod
    def _trade_inventory_positions(cls) -> tuple[tuple[float, float], ...]:
        return tuple(
            cls._trade_rect_center(108 + 18 * column, 142, 16, 16)
            for column in range(9)
        ) + tuple(
            cls._trade_rect_center(108 + 18 * column, 84 + 18 * row, 16, 16)
            for row in range(3) for column in range(9)
        )

    @classmethod
    def _inventory_texture_window(
        cls,
    ) -> tuple[tuple[float, float], tuple[float, float]]:
        """Return the UV scale/offset for the opaque 176 x 166 GUI region."""

        canvas = float(cls._GUI_TEXTURE_PIXELS)
        return (
            (cls._GUI_WIDTH_PIXELS / canvas, cls._GUI_HEIGHT_PIXELS / canvas),
            (0.0, (cls._GUI_TEXTURE_PIXELS - cls._GUI_HEIGHT_PIXELS) / canvas),
        )

    @classmethod
    def _gui_slot_center(cls, left: int, top: int) -> tuple[float, float]:
        """Map a native 18 px slot's top-left corner to camera.ui space."""

        panel_width, panel_height = cls._inventory_panel_scale()
        center_pixel = cls._SLOT_PIXELS * 0.5
        return (
            cls._GUI_PANEL_X
            - panel_width * 0.5
            + (float(left) + center_pixel) * cls._GUI_PIXEL,
            cls._GUI_PANEL_Y
            + panel_height * 0.5
            - (float(top) + center_pixel) * cls._GUI_PIXEL,
        )

    @classmethod
    def _gui_rect_center(
        cls,
        left: float,
        top: float,
        width: float,
        height: float,
    ) -> tuple[float, float]:
        panel_width, panel_height = cls._inventory_panel_scale()
        return (
            cls._GUI_PANEL_X
            - panel_width * 0.5
            + (float(left) + float(width) * 0.5) * cls._GUI_PIXEL,
            cls._GUI_PANEL_Y
            + panel_height * 0.5
            - (float(top) + float(height) * 0.5) * cls._GUI_PIXEL,
        )

    @staticmethod
    def _skin_texture_region(
        left: int,
        top: int,
        width: int,
        height: int,
    ) -> tuple[tuple[float, float], tuple[float, float]]:
        size = 64.0
        return (
            (float(width) / size, float(height) / size),
            (float(left) / size, (size - float(top) - float(height)) / size),
        )

    @classmethod
    def _hotbar_slot_positions(cls) -> tuple[tuple[float, float], ...]:
        return tuple(
            ((index - 4) * cls._SLOT_SPACING, cls._HOTBAR_Y)
            for index in range(cls.HOTBAR_SLOT_COUNT)
        )

    @classmethod
    def _inventory_slot_positions(cls) -> tuple[tuple[float, float], ...]:
        """Return screen positions in authoritative PlayerInventory order."""

        positions: list[tuple[float, float]] = [
            cls._gui_slot_center(7 + column * cls._SLOT_PIXELS, 141)
            for column in range(cls.HOTBAR_SLOT_COUNT)
        ]
        positions.extend(
            cls._gui_slot_center(
                7 + column * cls._SLOT_PIXELS,
                83 + row * cls._SLOT_PIXELS,
            )
            for row in range(3)
            for column in range(9)
        )
        return tuple(positions)

    @classmethod
    def _equipment_slot_positions(cls) -> dict[str, tuple[float, float]]:
        return {
            armor_slot: cls._gui_slot_center(7, 7 + index * cls._SLOT_PIXELS)
            for index, armor_slot in enumerate(ARMOR_SLOTS)
        }

    @classmethod
    def _crafting_slot_positions(
        cls, width: int, height: int
    ) -> tuple[tuple[float, float], ...]:
        columns = int(width)
        rows = int(height)
        if (columns, rows) == (3, 3):
            left, top = 29, 16
        else:
            left, top = 97, 17
        return tuple(
            cls._gui_slot_center(
                left + column * cls._SLOT_PIXELS,
                top + row * cls._SLOT_PIXELS,
            )
            for row in range(rows)
            for column in range(columns)
        )

    @classmethod
    def _crafting_output_position(cls, crafting_table: bool) -> tuple[float, float]:
        # crafting_table.png stores the result item at the 16 px rectangle
        # (124, 35), unlike the 18 px slot-origin coordinates used elsewhere.
        return (
            cls._gui_rect_center(124, 35, 16, 16)
            if crafting_table
            else cls._gui_slot_center(153, 27)
        )

    @classmethod
    def _furnace_slot_positions(cls) -> tuple[tuple[float, float], ...]:
        return (cls._gui_slot_center(55, 16), cls._gui_slot_center(55, 52))

    @classmethod
    def _furnace_output_position(cls) -> tuple[float, float]:
        return cls._gui_rect_center(116, 35, 16, 16)

    @classmethod
    def _chest_slot_positions(cls, *, shulker: bool = False) -> tuple[tuple[float, float], ...]:
        # Native chest is 176x168; Shulker uses the 176x166 inventory canvas.
        # Its container rows share y17/35/53 but its top edge is one pixel lower.
        offset = 0.0 if shulker else cls._GUI_PIXEL
        return tuple((x, y + offset)
                     for row in range(3) for column in range(9)
                     for x, y in (cls._gui_slot_center(7 + column * 18, 17 + row * 18),))

    @classmethod
    def _crafting_arrow_position(cls, crafting_table: bool) -> tuple[float, float]:
        # The extracted container textures already draw the arrow.  This
        # position is retained for the texture-missing fallback.
        left, top = ((92, 35) if crafting_table else (133, 27))
        return cls._gui_slot_center(left, top)

    @classmethod
    def slot_target_at(
        cls,
        x: float,
        y: float,
        *,
        crafting_table: bool = False,
        furnace: bool = False,
        chest: bool = False,
        shulker: bool = False,
        inventory_open: bool = True,
        include_hotbar_hud: bool = False,
    ) -> SlotTarget | None:
        """Pure hit-test used by pointer adapters and graphics-free tests."""

        px, py = float(x), float(y)
        chest = chest or shulker
        radius = cls._SLOT_HIT_HALF_EXTENT

        def hit(position: tuple[float, float]) -> bool:
            return abs(px - position[0]) <= radius and abs(py - position[1]) <= radius

        if inventory_open:
            if chest:
                for index, position in enumerate(cls._chest_slot_positions(shulker=shulker)):
                    if hit(position):
                        return SlotTarget("chest", index=index)
            for armor_slot, position in cls._equipment_slot_positions().items():
                if not chest and not furnace and not crafting_table and hit(position):
                    return SlotTarget("equipment", armor_slot=armor_slot)
            width = height = 3 if crafting_table else 2
            positions = (cls._furnace_slot_positions() if furnace
                         else cls._crafting_slot_positions(width, height))
            for index, position in enumerate(() if chest else positions):
                if hit(position):
                    return SlotTarget("crafting", index=index)
            output_position = (cls._furnace_output_position() if furnace
                               else cls._crafting_output_position(bool(crafting_table)))
            if not chest and hit(output_position):
                return SlotTarget("output", index=0)
            for index, position in enumerate(cls._inventory_slot_positions()):
                if hit(position):
                    return SlotTarget("inventory", index=index)
        if include_hotbar_hud:
            for index, position in enumerate(cls._hotbar_slot_positions()):
                if hit(position):
                    return SlotTarget("inventory", index=index)
        return None

    def _create_slot_widget(
        self,
        target: SlotTarget,
        position: tuple[float, float],
        *,
        scale: float = 0.050,
        visible: bool,
        name: str,
        show_frame: bool = True,
        interactive: bool = True,
        parent: Entity | None = None,
        z_offset: float = 0.0,
    ) -> _SlotWidget:
        x, y = position
        slot_parent = self if parent is None else parent
        highlight_texture = self.gui_textures.get("slot_highlight_back")
        highlight = Entity(
            parent=slot_parent,
            name=f"{name}_highlight",
            model="quad" if show_frame or interactive else None,
            texture=highlight_texture,
            position=(x, y, z_offset + self._SLOT_HIGHLIGHT_Z),
            scale=(scale * 24.0 / self._SLOT_PIXELS,) * 2,
            collider=None,
            color=(
                color.rgba32(255, 255, 255, 255)
                if highlight_texture is not None
                else color.rgba32(242, 242, 242, 245)
            ),
            enabled=False,
        )
        slot_texture = self.gui_textures.get("slot")
        frame_model = "quad" if show_frame or interactive else None
        frame = Entity(
            parent=slot_parent,
            name=name,
            model=frame_model,
            texture=slot_texture if show_frame else None,
            position=(x, y, z_offset + self._SLOT_FRAME_Z),
            scale=(scale, scale),
            collider="box" if interactive else None,
            color=(
                color.rgba32(255, 255, 255, 255)
                if show_frame and slot_texture is not None
                else color.rgba32(78, 78, 78, 245)
                if show_frame
                else color.rgba32(255, 255, 255, 0)
            ),
            enabled=visible and frame_model is not None,
        )
        frame.slot_target = target
        if interactive:
            self._entity_slot_targets[id(frame)] = target
        icon = Entity(
            parent=slot_parent,
            name=f"{name}_icon",
            model="quad",
            texture=None,
            position=(x, y, z_offset + self._SLOT_ICON_Z),
            scale=(
                scale * self._ITEM_PIXELS / self._SLOT_PIXELS,
                scale * self._ITEM_PIXELS / self._SLOT_PIXELS,
            ),
            collider=None,
            color=color.rgba32(255, 255, 255, 255),
            enabled=False,
        )
        fallback = Text(
            parent=slot_parent,
            text="",
            origin=(0, 0),
            position=(x, y, z_offset + self._SLOT_ICON_Z),
            scale=max(0.35, scale * 10.0),
            color=color.rgba32(235, 235, 235, 245),
            enabled=False,
        )
        count_text = Text(
            parent=slot_parent,
            text="",
            origin=(-0.5, -0.5),
            position=(
                x + scale * 0.24,
                y - scale * 0.27,
                z_offset + self._SLOT_TEXT_Z,
            ),
            scale=max(0.43, scale * 10.5),
            color=color.rgba32(255, 255, 255, 255),
            enabled=False,
        )
        durability_back = Entity(
            parent=slot_parent,
            name=f"{name}_durability_back",
            model="quad",
            position=(
                x,
                y - scale * 0.34,
                z_offset + self._SLOT_DURABILITY_BACK_Z,
            ),
            scale=(scale * 0.72, scale * 0.075),
            collider=None,
            color=color.rgba32(20, 20, 20, 245),
            enabled=False,
        )
        durability_fill = Entity(
            parent=slot_parent,
            name=f"{name}_durability_fill",
            model="quad",
            position=(
                x,
                y - scale * 0.34,
                z_offset + self._SLOT_DURABILITY_FILL_Z,
            ),
            scale=(scale * 0.68, scale * 0.045),
            collider=None,
            color=color.rgba32(0, 255, 0, 255),
            enabled=False,
        )
        return _SlotWidget(
            target,
            frame,
            highlight,
            icon,
            fallback,
            count_text,
            durability_back,
            durability_fill,
            float(scale),
        )

    @staticmethod
    def _fallback_item_label(item: str) -> str:
        words = item_display_name(item).replace("-", " ").split()
        if not words:
            return "?"
        return "".join(word[0] for word in words[:2]).upper()

    def _stack_texture(
        self, stack: ItemStack | None
    ) -> tuple[Texture | None, tuple[float, float], tuple[float, float]]:
        if stack is None:
            return None, (1.0, 1.0), (0.0, 0.0)
        texture = self.item_textures.get(stack.item)
        if texture is not None:
            return texture, (1.0, 1.0), (0.0, 0.0)
        block_id = block_id_from_item(stack.item)
        if block_id is None or self.block_atlas_texture is None:
            return None, (1.0, 1.0), (0.0, 0.0)
        tiles_x = max(1, int(getattr(game_settings, "ATLAS_TILES_X", 8)))
        tiles_y = max(1, int(getattr(game_settings, "ATLAS_TILES_Y", 8)))
        tile = int(BLOCK_TYPES[block_id].tiles[3])
        tile_x = tile % tiles_x
        png_row = tile // tiles_x
        return (
            self.block_atlas_texture,
            (1.0 / tiles_x, 1.0 / tiles_y),
            (tile_x / tiles_x, (tiles_y - 1 - png_row) / tiles_y),
        )

    def _paint_slot_widget(
        self,
        widget: _SlotWidget,
        stack: ItemStack | None,
        *,
        visible: bool,
        selected: bool = False,
    ) -> None:
        widget.stack = stack
        widget.frame.enabled = bool(visible and widget.frame.model is not None)
        widget.highlight.enabled = bool(
            visible and selected and widget.highlight.model is not None
        )
        texture, texture_scale, texture_offset = self._stack_texture(stack)
        if stack is None and widget.empty_texture is not None:
            texture = widget.empty_texture
        widget.icon.texture = texture
        widget.icon.texture_scale = texture_scale
        widget.icon.texture_offset = texture_offset
        widget.icon.enabled = bool(visible and texture is not None)
        widget.fallback_text.text = (
            self._fallback_item_label(stack.item)
            if stack is not None and texture is None
            else ""
        )
        widget.fallback_text.enabled = bool(visible and widget.fallback_text.text)
        widget.count_text.text = str(stack.count) if stack is not None and stack.count > 1 else ""
        widget.count_text.enabled = bool(visible and widget.count_text.text)
        bar = durability_bar_state(stack)
        widget.durability_back.enabled = bool(visible and bar.visible)
        widget.durability_fill.enabled = bool(visible and bar.visible)
        full_width = widget.scale * 0.68
        width = max(0.001, full_width * bar.fraction)
        center_x = widget.durability_back.x - full_width * 0.5 + width * 0.5
        widget.durability_fill.x = center_x
        widget.durability_fill.scale = (width, 0.0023)
        widget.durability_fill.color = color.rgb32(*bar.rgb)

    @staticmethod
    def _armor_icon_states(points: int) -> tuple[str, ...]:
        half_units = max(0, min(20, int(points)))
        full, half = divmod(half_units, 2)
        return tuple(
            "full" if index < full else "half" if index == full and half else "empty"
            for index in range(10)
        )

    @classmethod
    def _health_hud_positions(
        cls,
        aspect_ratio: float,
    ) -> tuple[float, tuple[float, ...]]:
        """Return camera.ui X positions with a fixed inset from its left edge."""

        try:
            aspect = float(aspect_ratio)
        except (TypeError, ValueError):
            aspect = cls._DEFAULT_UI_ASPECT_RATIO
        if not math.isfinite(aspect) or aspect <= 0.0:
            aspect = cls._DEFAULT_UI_ASPECT_RATIO
        left_edge = -0.5 * aspect
        health_x = left_edge + cls._HEALTH_TEXT_LEFT_MARGIN
        hearts = tuple(
            left_edge + cls._FIRST_HEART_LEFT_MARGIN + index * cls._HEART_SPACING
            for index in range(10)
        )
        return health_x, hearts

    @classmethod
    def _current_ui_aspect_ratio(cls) -> float:
        try:
            aspect = float(window.aspect_ratio)
        except (AttributeError, TypeError, ValueError):
            return cls._DEFAULT_UI_ASPECT_RATIO
        if not math.isfinite(aspect) or aspect <= 0.0:
            return cls._DEFAULT_UI_ASPECT_RATIO
        return aspect

    def _update_hud_layout(self, *, force: bool = False) -> None:
        aspect = self._current_ui_aspect_ratio()
        if (
            not force
            and self._hud_aspect_ratio is not None
            and math.isclose(aspect, self._hud_aspect_ratio, abs_tol=1e-6)
        ):
            return
        health_x, heart_positions = self._health_hud_positions(aspect)
        self.health_text.x = health_x
        for icon, x in zip(self.heart_icons, heart_positions):
            icon.x = x
        armor_text = getattr(self, "armor_text", None)
        if armor_text is not None:
            armor_text.x = health_x
        for icon, x in zip(getattr(self, "armor_icons", ()), heart_positions):
            icon.x = x
        self._hud_aspect_ratio = aspect

    def _update_crosshair_visibility(self) -> None:
        locked = bool(getattr(mouse, "locked", False))
        os_cursor_visible = bool(getattr(mouse, "visible", not locked))
        modal_open = bool(
            getattr(self, "_inventory_open", False)
            or getattr(self, "_trade_open", False)
        )
        self.crosshair.enabled = locked and not os_cursor_visible and not modal_open

    def _gameplay_hud_visible(self) -> bool:
        return not (self._inventory_open or self._trade_open)

    @staticmethod
    def _hide_slot_widget(widget: _SlotWidget) -> None:
        for part in (
            widget.frame,
            widget.highlight,
            widget.icon,
            widget.fallback_text,
            widget.count_text,
            widget.durability_back,
            widget.durability_fill,
        ):
            part.enabled = False

    def _apply_modal_visibility(self) -> None:
        """Keep the world HUD out of modal inventory/trading composition."""

        gameplay_visible = self._gameplay_hud_visible()
        self.selected_text.enabled = gameplay_visible
        self.health_text.enabled = gameplay_visible
        for icon in self.heart_icons:
            icon.enabled = gameplay_visible
        self.help_text.enabled = gameplay_visible and self._help_requested
        self.debug_text.enabled = gameplay_visible and self._debug_enabled
        self.target_text.enabled = gameplay_visible
        self.status_text.enabled = gameplay_visible
        self.modal_status_text.enabled = (
            not gameplay_visible and self._status_remaining > 0.0
        )
        self.loading_text.enabled = gameplay_visible and not self.player.movement_ready
        if not gameplay_visible:
            for widget in self.hotbar_widgets:
                self._hide_slot_widget(widget)
            self.tool_icon.enabled = False
            self.tool_text.enabled = False
            self.armor_text.enabled = False
            for icon in self.armor_icons:
                icon.enabled = False
            self.loot_panel.enabled = False
            self.loot_title.enabled = False
            for icon, count in zip(self.loot_icons, self.loot_counts):
                icon.enabled = False
                count.enabled = False
            return

        inventory = self._inventory_model
        if inventory is not None:
            self.set_hotbar_stacks(
                inventory.slot_snapshot()[: self.HOTBAR_SLOT_COUNT],
                inventory.selected_hotbar_slot,
            )
            self.set_armor_points(int(getattr(inventory, "armor_points", 0)))
        self._sync_tool_indicator()

    def set_mob_manager(self, mob_manager: MobManager) -> None:
        self.mob_manager = mob_manager

    def set_atmosphere(self, atmosphere: AtmosphereManager) -> None:
        self.atmosphere = atmosphere

    def set_inventory_model(self, inventory: PlayerInventory | None) -> None:
        """Bind the ordered inventory used by slots, armor and damage."""

        if inventory is not None and not all(
            callable(getattr(inventory, name, None))
            for name in ("slot_snapshot", "equipment_snapshot", "click_slot")
        ):
            raise TypeError("Inventory model does not expose the ordered slot API")
        self._inventory_model = inventory
        self._inventory_revision = -1
        if inventory is None:
            self.player_armor_preview.sync({})
        self.sync_inventory_view(force=True)

    def bind_inventory(self, inventory: PlayerInventory | None) -> None:
        """Compatibility-friendly alias for :meth:`set_inventory_model`."""

        self.set_inventory_model(inventory)

    def sync_inventory_view(self, *, force: bool = False) -> bool:
        inventory = getattr(self, "_inventory_model", None)
        if inventory is None:
            return False
        revision = int(getattr(inventory, "revision", -1))
        if not force and revision == getattr(self, "_inventory_revision", -2):
            return False
        self._inventory_revision = revision
        slots = tuple(inventory.slot_snapshot())
        equipment = dict(inventory.equipment_snapshot())
        selected = int(getattr(inventory, "selected_hotbar_slot", 0))
        self.set_inventory_slots(
            slots,
            selected_index=selected,
            equipment=equipment,
        )
        self._inventory_counts = dict(inventory.snapshot())
        self._sync_tool_indicator()
        self._render_inventory_items()
        if self._trade_open:
            self._refresh_trade_view()
        return True

    def set_inventory_slots(
        self,
        stacks: Sequence[ItemStack | None],
        *,
        selected_index: int = 0,
        equipment: Mapping[str, ItemStack | None] | None = None,
        crafting_grid: Sequence[ItemStack | None] | None = None,
    ) -> None:
        """Present one authoritative 36-slot inventory snapshot."""

        values = tuple(stacks)
        if len(values) != self.INVENTORY_SLOT_COUNT:
            raise ValueError("Inventory UI requires exactly 36 ordered slots")
        selected = max(0, min(self.HOTBAR_SLOT_COUNT - 1, int(selected_index)))
        self.set_hotbar_stacks(values[: self.HOTBAR_SLOT_COUNT], selected)
        for index, (widget, stack) in enumerate(zip(self.inventory_widgets, values)):
            self._paint_slot_widget(
                widget,
                stack,
                visible=self._inventory_open or self._trade_open,
                selected=index == selected and index < self.HOTBAR_SLOT_COUNT,
            )
        worn = equipment or {}
        equipment_visible = (
            self._inventory_open
            and not self._crafting_table_mode
            and not self._furnace_mode
            and self._chest is None
        )
        self.player_armor_preview.sync(worn, visible=equipment_visible)
        for armor_slot, widget in self.equipment_widgets.items():
            self._paint_slot_widget(
                widget,
                worn.get(armor_slot),
                visible=equipment_visible,
            )
        if crafting_grid is not None:
            self.set_crafting_grid(
                crafting_grid,
                width=self._crafting_width,
                height=self._crafting_height,
            )
        inventory = getattr(self, "_inventory_model", None)
        self.set_armor_points(int(getattr(inventory, "armor_points", 0)))

    def set_hotbar_stacks(
        self,
        stacks: Sequence[ItemStack | None],
        selected_index: int,
    ) -> None:
        """Render the real nine ordered hotbar stacks, counts and wear bars."""

        values = tuple(stacks)
        if len(values) != self.HOTBAR_SLOT_COUNT:
            raise ValueError("Hotbar requires exactly nine stacks")
        selected = max(0, min(self.HOTBAR_SLOT_COUNT - 1, int(selected_index)))
        hud_visible = self._gameplay_hud_visible()
        for index, (widget, stack) in enumerate(zip(self.hotbar_widgets, values)):
            self._paint_slot_widget(
                widget,
                stack,
                visible=hud_visible,
                selected=index == selected,
            )
        held = values[selected]
        self.set_held_item(held.item if held is not None else None)

    def set_held_item(self, item_key: str | None) -> None:
        if item_key is None:
            self.selected_text.text = "Empty hand"
            return
        try:
            self.selected_text.text = item_display_name(str(item_key))
        except ValueError:
            self.selected_text.text = str(item_key)

    def _sync_tool_indicator(self) -> None:
        # Flint and Steel is used from the selected hotbar slot with right click.
        self.tool_icon.enabled = False
        self.tool_text.enabled = False
        self.tool_text.text = ""

    def set_armor_points(self, points: int) -> None:
        value = max(0, min(20, int(points)))
        visible = value > 0 and self._gameplay_hud_visible()
        states = self._armor_icon_states(value)
        for icon, state in zip(self.armor_icons, states):
            texture = self.armor_hud_textures.get(state)
            icon.texture = texture
            icon.color = (
                color.rgba32(255, 255, 255, 255)
                if texture is not None
                else color.rgba32(205, 220, 235, 240)
            )
            icon.enabled = visible
        self.armor_text.text = f"Armor {value:02d}/20" if value else ""
        self.armor_text.enabled = visible

    @property
    def cursor_stack(self) -> ItemStack | None:
        return self._cursor_stack

    def set_mobile_pointer(self, x: float, y: float, *, active: bool = True) -> None:
        """Accept a canvas-relative position; active means the position is valid.

        Keep it valid after touch release so a carried item stays at that point.
        """

        if not active:
            self._mobile_pointer = None
            return
        px, py = float(x), float(y)
        if not math.isfinite(px) or not math.isfinite(py):
            return
        self._mobile_pointer = (max(0.0, min(1.0, px)), max(0.0, min(1.0, py)))
        if self._cursor_stack is not None and (self._inventory_open or self._trade_open):
            self.set_cursor_stack(self._cursor_stack, self._pointer_position())

    def _pointer_position(self) -> Sequence[float] | None:
        pointer = self._mobile_pointer
        if pointer is not None:
            return ((pointer[0] - 0.5) * self._current_ui_aspect_ratio(), 0.5 - pointer[1])
        return getattr(mouse, "position", None)

    def _slot_target_for_pointer(self) -> SlotTarget | None:
        if self._mobile_pointer is None:
            return self.slot_target_for_entity(getattr(mouse, "hovered_entity", None))
        x, y = self._pointer_position()[:2]
        if self._inventory_open:
            return self.slot_target_at(
                x, y,
                crafting_table=self._crafting_table_mode,
                furnace=self._furnace_mode,
                chest=self._chest is not None,
                shulker=self._chest is not None and self._chest.kind == "shulker_box",
            )
        if self._trade_open:
            frames = [widget.frame for widget in self.inventory_widgets]
            frames.extend(widget.frame for widget in self.trade_input_widgets)
            frames.extend((self.trade_output_widget.frame, *self.trade_rows, self.trade_scrollbar))
            for frame in frames:
                if (frame.enabled
                        and abs(x - frame.x) <= abs(frame.scale_x) * 0.5
                        and abs(y - frame.y) <= abs(frame.scale_y) * 0.5):
                    return self.slot_target_for_entity(frame)
        return None

    def _move_slot_widget(self, widget: _SlotWidget, position: tuple[float, float]) -> None:
        x, y = float(position[0]), float(position[1])
        scale = float(widget.scale)
        widget.frame.x, widget.frame.y = x, y
        widget.highlight.x, widget.highlight.y = x, y
        widget.icon.x, widget.icon.y = x, y
        widget.fallback_text.x, widget.fallback_text.y = x, y
        widget.count_text.x = x + scale * 0.24
        widget.count_text.y = y - scale * 0.27
        widget.durability_back.x = x
        widget.durability_back.y = y - scale * 0.34
        widget.durability_fill.y = y - scale * 0.34

    def set_cursor_stack(
        self,
        stack: ItemStack | None,
        pointer: Sequence[float] | None = None,
    ) -> None:
        self._cursor_stack = stack
        if pointer is None and self._mobile_pointer is not None:
            pointer = self._pointer_position()
        if pointer is not None:
            values = tuple(pointer)
            if len(values) >= 2:
                self._move_slot_widget(
                    self.cursor_widget, (float(values[0]), float(values[1]))
                )
        self._paint_slot_widget(
            self.cursor_widget,
            stack,
            visible=(self._inventory_open or self._trade_open) and stack is not None,
        )

    def set_slot_action_handler(self, handler: SlotActionHandler | None) -> None:
        """Install an optional centralized slot callback.

        The callback receives ``(target, button, shift, cursor_stack)`` and must
        return the new cursor stack.  With no callback, the UI operates a bound
        :class:`PlayerInventory` directly.
        """

        self._slot_action_handler = handler

    def set_crafting_access_provider(
        self,
        provider: CraftingAccessProvider | None,
    ) -> None:
        """Bind the live crafting-table range check used by the 3x3 grid.

        A 3x3 grid is only authoritative while this callback confirms access.
        Keeping the check in the output path prevents one stale UI frame from
        granting table-only recipes after a teleport or dimension switch.
        """

        self._crafting_access_provider = provider
        self.refresh_crafting_access()

    def set_furnace_access_provider(
        self,
        provider: CraftingAccessProvider | None,
    ) -> None:
        """Bind the live furnace range check used by validated smelting."""

        self._furnace_access_provider = provider
        self._refresh_crafting_output()
        self._paint_crafting_widgets()

    def set_chest_access_provider(self, provider: CraftingAccessProvider | None) -> None:
        self._chest_access_provider = provider

    def _live_chest_access(self) -> bool:
        if not self._inventory_open or self._chest is None:
            return False
        try:
            return self._chest_access_provider is None or bool(self._chest_access_provider())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return False

    def _station_mutation_allowed(self) -> bool:
        if ((self._chest is not None and not self._live_chest_access())
                or (self._furnace_mode and not self._live_furnace_access())):
            self.show_inventory(self._inventory_open)
            self.show_status("Station is out of reach", 1.0)
            return False
        self.refresh_station_contents()
        return True

    def refresh_station_contents(self) -> None:
        """Read the world-owned model after the independent furnace clock."""
        if self._furnace_mode and self._furnace_persistent:
            self._crafting_grid = [self._furnace.input, self._furnace.fuel, None, None]
            self._crafting_output = self._furnace.output
            self._paint_crafting_widgets()
        if self._chest is not None:
            self._paint_chest_widgets()

    def _paint_chest_widgets(self) -> None:
        for index, widget in enumerate(self.chest_widgets):
            self._paint_slot_widget(widget,
                self._chest.slots[index] if self._chest is not None else None,
                visible=self._inventory_open and self._chest is not None)

    def set_transient_stack_handler(
        self,
        handler: TransientStackHandler | None,
    ) -> None:
        """Install the world-drop fallback for cursor/crafting remainders.

        The bound :class:`PlayerInventory` always gets first chance to accept
        returned stacks.  Only a physical-capacity remainder reaches this
        callback.  If no callback is available yet, the stacks stay in a
        recoverable pending queue rather than disappearing.
        """

        self._transient_stack_handler = handler
        if handler is not None and self._pending_transient_stacks:
            self._recover_stacks(())

    @property
    def pending_transient_stacks(self) -> tuple[ItemStack, ...]:
        """Stacks retained because neither inventory nor world accepted them."""

        return tuple(self._pending_transient_stacks)

    def transient_stack_snapshot(self) -> tuple[ItemStack, ...]:
        """Return all UI-owned stacks without changing the live interface.

        Periodic and manual saves use this immutable view so saving while a
        cursor or crafting grid is populated cannot clear, drop, or duplicate
        the player's items.
        """

        grid = (() if self._furnace_persistent else
                tuple(stack for stack in self._crafting_grid if stack is not None))
        cursor = () if self._cursor_stack is None else (self._cursor_stack,)
        smelted = (() if self._furnace_persistent or self._furnace.output is None
                   else (self._furnace.output,))
        payments = tuple(stack for stack in self._trade_inputs if stack is not None)
        return (*self._pending_transient_stacks, *cursor, *grid, *smelted, *payments)

    def _live_crafting_table_access(self) -> bool:
        if not self._inventory_open or not self._crafting_table_mode:
            return False
        provider = self._crafting_access_provider
        if provider is None:
            # Standalone UI integrations may explicitly open a table without a
            # gameplay controller.  Width alone is deliberately insufficient.
            return True
        try:
            return bool(provider())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return False

    def _live_furnace_access(self) -> bool:
        if not self._inventory_open or not self._furnace_mode:
            return False
        provider = self._furnace_access_provider
        if provider is None:
            return True
        try:
            return bool(provider())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return False

    def refresh_crafting_access(self) -> bool:
        """Revalidate table access and safely fall back to the 2x2 inventory."""

        available = self._live_crafting_table_access()
        if self._crafting_table_mode and not available:
            opened = self._inventory_open
            furnace = self._furnace_mode
            self.show_inventory(opened, crafting_table=False, furnace=furnace)
            if opened:
                self.show_status("Crafting table is out of reach", 1.0)
            return False
        self._refresh_crafting_output()
        self._paint_crafting_widgets()
        return available

    def _recover_stacks(
        self,
        stacks: Iterable[ItemStack],
    ) -> tuple[ItemStack, ...]:
        """Return stacks to inventory, then drop or retain every remainder."""

        incoming = [*self._pending_transient_stacks, *stacks]
        self._pending_transient_stacks = []
        unhandled: list[ItemStack] = []
        for stack in incoming:
            remainder = stack
            if self._inventory_model is not None:
                remainder = self._inventory_model.insert(stack)
            if remainder is None:
                continue
            handler = self._transient_stack_handler
            if handler is None:
                unhandled.append(remainder)
                continue
            try:
                accepted = handler(remainder)
            except Exception:
                accepted = False
            if accepted is False:
                unhandled.append(remainder)
        self._pending_transient_stacks = unhandled
        return tuple(unhandled)

    def recover_transient_stacks(self) -> tuple[ItemStack, ...]:
        """Safely relinquish all cursor and crafting-grid item ownership.

        Returns any stacks still pending because no world-drop handler was
        available.  Runtime integration normally returns an empty tuple.
        World-owned chest/furnace slots remain in their station. Standalone
        furnace surfaces retain the legacy temporary ownership behavior.
        """

        stacks = ([] if self._furnace_persistent else
                  [stack for stack in self._crafting_grid if stack is not None])
        stacks.extend(stack for stack in self._trade_inputs if stack is not None)
        self._trade_inputs = [None, None]
        if not self._furnace_persistent and self._furnace.output is not None:
            stacks.append(self._furnace.output)
        if not self._furnace_persistent:
            self._furnace = FurnaceState()
        if self._cursor_stack is not None:
            stacks.insert(0, self._cursor_stack)
        self._cursor_stack = None
        self._drag_targets = []
        self._pointer_drag_button = None
        self._crafting_grid = (
            [self._furnace.input, self._furnace.fuel, None, None]
            if self._furnace_persistent else
            [None] * (self._crafting_width * self._crafting_height)
        )
        pending = self._recover_stacks(stacks)
        self._refresh_crafting_output()
        self._paint_crafting_widgets()
        self.set_cursor_stack(None)
        self.sync_inventory_view(force=True)
        return pending

    def slot_target_for_entity(self, entity: object | None) -> SlotTarget | None:
        if entity is None:
            return None
        target = getattr(entity, "slot_target", None)
        if isinstance(target, SlotTarget):
            return target
        return self._entity_slot_targets.get(id(entity))

    def handle_slot_action(
        self,
        target: SlotTarget,
        *,
        button: MouseButton = "left",
        shift: bool = False,
    ) -> ItemStack | None:
        if button not in {"left", "right"}:
            raise ValueError("Slot button must be 'left' or 'right'")
        if not self._station_mutation_allowed():
            return self._cursor_stack
        if self._slot_action_handler is not None:
            result = self._slot_action_handler(
                target, button, bool(shift), self._cursor_stack
            )
            self.set_cursor_stack(result)
            self.sync_inventory_view(force=True)
            return result
        if target.kind == "inventory":
            return self.click_inventory_slot(target.index, button=button, shift=shift)
        if target.kind == "chest":
            return self.click_chest_slot(target.index, button=button, shift=shift)
        if target.kind == "equipment":
            return self.click_equipment_slot(target.armor_slot, button=button)
        if target.kind == "crafting":
            if shift and self._furnace_mode and self._inventory_model is not None:
                slot = int(target.index)
                if slot in (0, 1) and self._crafting_grid[slot] is not None:
                    self._crafting_grid[slot] = self._inventory_model.insert(self._crafting_grid[slot])
                    self._commit_furnace_slots()
                    self._refresh_crafting_output()
                    self._paint_crafting_widgets()
                    self.sync_inventory_view(force=True)
                return self._cursor_stack
            return self.click_crafting_slot(target.index, button=button)
        if target.kind == "output":
            return self.take_crafting_output(shift=shift, button=button)
        if target.kind == "trade":
            self.select_villager_trade(target.index)
        elif target.kind == "trade_input":
            return self.click_trade_input(target.index, button=button, shift=shift)
        elif target.kind == "trade_output":
            return self.take_villager_trade_output(shift=shift)
        elif target.kind == "trade_scroll":
            self.cycle_villager_trade(-1 if button == "right" else 1)
        return self._cursor_stack

    def click_inventory_slot(
        self,
        index: int,
        *,
        button: MouseButton = "left",
        shift: bool = False,
    ) -> ItemStack | None:
        inventory = self._inventory_model
        if inventory is None:
            return self._cursor_stack
        if not self._station_mutation_allowed():
            return self._cursor_stack
        slot = int(index)
        if shift:
            stack = inventory.slot(slot)
            if stack is not None:
                if self._chest is not None:
                    self._shift_inventory_to_chest(slot, stack)
                    self.sync_inventory_view(force=True)
                    return self._cursor_stack
                if self._trade_open and self._shift_inventory_to_trade(slot, stack):
                    self.sync_inventory_view(force=True)
                    return self._cursor_stack
                if self._furnace_mode and self._shift_inventory_to_furnace(slot, stack):
                    self.sync_inventory_view(force=True)
                    return self._cursor_stack
                armor_slot = ITEM_DEFINITIONS[stack.item].armor_slot
                if armor_slot and inventory.equipment_slot(armor_slot) is None:
                    inventory.equip_from_slot(slot, armor_slot)
                else:
                    targets: Iterable[int] = (
                        range(9, 36) if slot < 9 else range(0, 9)
                    )
                    inventory.transfer_slot(slot, targets)
        else:
            self._cursor_stack = inventory.click_slot(
                slot, self._cursor_stack, button=button
            )
        self.set_cursor_stack(self._cursor_stack)
        self.sync_inventory_view(force=True)
        if self._trade_open:
            self._refresh_trade_view()
        return self._cursor_stack

    def click_chest_slot(self, index: int, *, button: MouseButton = "left", shift: bool = False) -> ItemStack | None:
        if not self._station_mutation_allowed() or self._chest is None:
            return self._cursor_stack
        slot = int(index)
        if not 0 <= slot < 27:
            raise IndexError("Chest slot is outside the container")
        stack = self._chest.slots[slot]
        if not shift and not self._chest.accepts(self._cursor_stack):
            return self._cursor_stack
        if shift and self._inventory_model is not None:
            if stack is not None:
                self._chest.slots[slot] = self._inventory_model.insert(stack)
        else:
            self._chest.slots[slot], self._cursor_stack = self._click_virtual_stack(stack, self._cursor_stack, button)
        self._paint_chest_widgets()
        self.set_cursor_stack(self._cursor_stack)
        self.sync_inventory_view(force=True)
        return self._cursor_stack

    def _shift_inventory_to_chest(self, slot: int, stack: ItemStack) -> None:
        if self._chest is None or self._inventory_model is None:
            return
        if not self._chest.accepts(stack):
            return
        remaining = stack.count
        for empty_pass in (False, True):
            for index, current in enumerate(self._chest.slots):
                if remaining <= 0:
                    break
                if empty_pass != (current is None):
                    continue
                if current is not None and (current.item, current.damage) != (stack.item, stack.damage):
                    continue
                amount = min(remaining, item_stack_limit(stack.item) - (current.count if current else 0))
                if amount > 0:
                    extracted = self._inventory_model.extract_slot(slot, amount)
                    if extracted is None:
                        return
                    self._chest.slots[index] = stack.with_count((current.count if current else 0) + extracted.count)
                    remaining -= extracted.count
        self._paint_chest_widgets()

    def _shift_inventory_to_furnace(self, slot: int, stack: ItemStack) -> bool:
        target = (0 if furnace_recipe_for_input(stack.item) is not None
                  else 1 if furnace_fuel_seconds(stack.item) > 0 else -1)
        if target < 0:
            return False
        current = self._crafting_grid[target]
        if current is not None and (current.item != stack.item or current.damage != stack.damage):
            return True
        room = item_stack_limit(stack.item) - (current.count if current is not None else 0)
        amount = min(room, stack.count)
        if amount > 0 and self._inventory_model is not None:
            extracted = self._inventory_model.extract_slot(slot, amount)
            if extracted is not None:
                self._crafting_grid[target] = stack.with_count(amount + (current.count if current else 0))
                self._commit_furnace_slots()
                self._refresh_crafting_output()
                self._paint_crafting_widgets()
        return True

    def click_equipment_slot(
        self,
        armor_slot: str,
        *,
        button: MouseButton = "left",
    ) -> ItemStack | None:
        inventory = self._inventory_model
        if inventory is None or self._chest is not None:
            return self._cursor_stack
        self._cursor_stack = inventory.click_equipment(
            armor_slot, self._cursor_stack, button=button
        )
        self.set_cursor_stack(self._cursor_stack)
        self.sync_inventory_view(force=True)
        return self._cursor_stack

    @staticmethod
    def _click_virtual_stack(
        current: ItemStack | None,
        cursor: ItemStack | None,
        button: MouseButton,
    ) -> tuple[ItemStack | None, ItemStack | None]:
        if button not in {"left", "right"}:
            raise ValueError("Slot button must be 'left' or 'right'")
        if cursor is None:
            if current is None:
                return None, None
            amount = current.count if button == "left" else math.ceil(current.count / 2)
            remaining = current.count - amount
            slot = current.with_count(remaining) if remaining else None
            return slot, current.with_count(amount)
        if current is None:
            amount = 1 if button == "right" else cursor.count
            slot = cursor.with_count(amount)
            remaining = cursor.count - amount
            carried = cursor.with_count(remaining) if remaining else None
            return slot, carried
        limit = item_stack_limit(cursor.item)
        if (current.item == cursor.item and current.damage == cursor.damage
                and current.count >= limit):
            return current, cursor
        if (
            current.item == cursor.item
            and current.damage == cursor.damage
            and current.count < limit
        ):
            moved = min(1 if button == "right" else cursor.count, limit - current.count)
            slot = current.with_count(current.count + moved)
            remaining = cursor.count - moved
            carried = cursor.with_count(remaining) if remaining else None
            return slot, carried
        if button == "left":
            return cursor, current
        return current, cursor

    def set_crafting_grid(
        self,
        stacks: Sequence[ItemStack | None],
        *,
        width: int = 2,
        height: int = 2,
    ) -> None:
        grid_width, grid_height = int(width), int(height)
        if grid_width not in {2, 3} or grid_height not in {2, 3}:
            raise ValueError("Crafting UI supports 2x2 or 3x3 grids")
        values = list(stacks)
        if len(values) != grid_width * grid_height:
            raise ValueError("Crafting-grid length does not match its dimensions")
        if self._furnace_mode and (
            (grid_width, grid_height) != (2, 2) or any(values[2:])
        ):
            raise ValueError("Furnace input and fuel occupy only slots 0 and 1")
        self._crafting_width = grid_width
        self._crafting_height = grid_height
        self._crafting_grid = values
        self._commit_furnace_slots()
        self._refresh_crafting_output()
        self._paint_crafting_widgets()

    @property
    def crafting_grid(self) -> tuple[ItemStack | None, ...]:
        return tuple(self._crafting_grid)

    @property
    def validated_crafting_output(self) -> ItemStack | None:
        return self._crafting_output

    def _commit_furnace_slots(self) -> None:
        if self._furnace_mode:
            self._furnace.input, self._furnace.fuel = self._crafting_grid[:2]

    def _refresh_crafting_output(self) -> None:
        if self._furnace_mode:
            if self._furnace_persistent:
                self._crafting_grid = [self._furnace.input, self._furnace.fuel, None, None]
            else:
                self._commit_furnace_slots()
            self._crafting_output = self._furnace.output
            return
        table_access = (
            self._crafting_width == 3
            and self._crafting_height == 3
            and self._live_crafting_table_access()
        )
        self._crafting_output = crafting_result(
            self._crafting_grid,
            self._crafting_width,
            self._crafting_height,
            table=table_access,
        )

    def _paint_crafting_widgets(self) -> None:
        active_count = (0 if self._chest is not None else
                        2 if self._furnace_mode else self._crafting_width * self._crafting_height)
        table_mode = self._crafting_width == 3 and self._crafting_height == 3
        active_positions = (
            self._furnace_slot_positions() if self._furnace_mode
            else self._crafting_slot_positions(self._crafting_width, self._crafting_height)
        )
        for index, widget in enumerate(self.crafting_widgets):
            if index < active_count:
                self._move_slot_widget(widget, active_positions[index])
            self._paint_slot_widget(
                widget,
                self._crafting_grid[index] if index < active_count else None,
                visible=self._inventory_open and index < active_count,
            )
        self._move_slot_widget(
            self.crafting_output_widget,
            self._furnace_output_position() if self._furnace_mode
            else self._crafting_output_position(table_mode),
        )
        self._paint_slot_widget(
            self.crafting_output_widget,
            self._crafting_output,
            visible=self._inventory_open and self._chest is None,
        )
        arrow_x, arrow_y = self._crafting_arrow_position(table_mode)
        self.crafting_arrow.x = arrow_x
        self.crafting_arrow.y = arrow_y
        self.crafting_arrow.enabled = bool(
            self._inventory_open and self._chest is None and self.inventory_panel.texture is None
        )
        self._paint_furnace_progress()

    def _paint_furnace_progress(self) -> None:
        active = self._inventory_open and self._furnace_mode
        flame_pixels = min(14, math.ceil(self._furnace.burn_fraction * 14))
        progress_pixels = min(24, int(self._furnace.cook_fraction * 24))
        self.furnace_flame.enabled = bool(active and flame_pixels and self.furnace_flame.texture)
        self.furnace_progress.enabled = bool(active and progress_pixels and self.furnace_progress.texture)
        if flame_pixels:
            self.furnace_flame.position = (*self._gui_rect_center(56, 50 - flame_pixels, 14, flame_pixels), 0.04)
            self.furnace_flame.scale = (14 * self._GUI_PIXEL, flame_pixels * self._GUI_PIXEL)
            self.furnace_flame.texture_scale = (1, flame_pixels / 14)
            self.furnace_flame.texture_offset = (0, 0)
        if progress_pixels:
            self.furnace_progress.position = (*self._gui_rect_center(79, 34, progress_pixels, 16), 0.04)
            self.furnace_progress.scale = (progress_pixels * self._GUI_PIXEL, 16 * self._GUI_PIXEL)
            self.furnace_progress.texture_scale = (progress_pixels / 24, 1)
            self.furnace_progress.texture_offset = (0, 0)

    def _update_furnace(self, dt: float) -> None:
        if not self._furnace_mode or not self._live_furnace_access():
            return
        if self._furnace_persistent:
            return
        self._refresh_crafting_output()
        if self._furnace.tick(dt):
            self._crafting_grid[0] = self._furnace.input
            self._crafting_grid[1] = self._furnace.fuel
            self._crafting_output = self._furnace.output
            self._paint_crafting_widgets()
        else:
            self._paint_furnace_progress()

    def _furnace_slot_accepts(self, slot: int, stack: ItemStack | None) -> bool:
        if not self._furnace_mode:
            return True
        if slot not in (0, 1):
            return False
        return slot == 0 or stack is None or furnace_fuel_seconds(stack.item) > 0

    def click_crafting_slot(
        self,
        index: int,
        *,
        button: MouseButton = "left",
    ) -> ItemStack | None:
        if self._chest is not None or not self._station_mutation_allowed():
            return self._cursor_stack
        slot = int(index)
        if not 0 <= slot < len(self._crafting_grid):
            raise IndexError("Crafting slot is outside the active grid")
        if not self._furnace_slot_accepts(slot, self._cursor_stack):
            return self._cursor_stack
        current, cursor = self._click_virtual_stack(
            self._crafting_grid[slot], self._cursor_stack, button
        )
        self._crafting_grid[slot] = current
        self._cursor_stack = cursor
        self._commit_furnace_slots()
        self._refresh_crafting_output()
        self._paint_crafting_widgets()
        self.set_cursor_stack(cursor)
        return cursor

    def take_crafting_output(self, *, shift: bool = False, button: MouseButton = "left") -> ItemStack | None:
        if self._chest is not None:
            return self._cursor_stack
        if self._furnace_persistent:
            self.refresh_station_contents()
        if self._furnace_mode and not self._live_furnace_access():
            self.show_inventory(self._inventory_open, furnace=False)
            if self._inventory_open:
                self.show_status("Furnace is out of reach", 1.0)
            return self._cursor_stack
        if self._crafting_width == 3 and not self._live_crafting_table_access():
            # Access can change between rendered frames, so validate again on
            # the exact mutation boundary before consuming ingredients.
            self.refresh_crafting_access()
            return self._cursor_stack
        if self._furnace_mode:
            return self._take_furnace_output(shift=shift, button=button)
        crafted = consume_crafting_grid(
            self._crafting_grid,
            self._crafting_width,
            self._crafting_height,
            table=self._live_crafting_table_access(),
        )
        if crafted is None:
            return self._cursor_stack
        output = crafted.output
        if shift and self._inventory_model is not None:
            remainder = self._inventory_model.insert(output, allow_partial=False)
            if remainder is not None:
                self.show_status("Inventory full", 1.0)
                return self._cursor_stack
        else:
            cursor = self._cursor_stack
            if cursor is None:
                self._cursor_stack = output
            elif cursor.item == output.item and cursor.damage == output.damage:
                limit = item_stack_limit(output.item)
                if cursor.count + output.count > limit:
                    return cursor
                self._cursor_stack = cursor.with_count(cursor.count + output.count)
            else:
                return cursor
        self._crafting_grid = list(crafted.slots)
        self._refresh_crafting_output()
        self._paint_crafting_widgets()
        self.set_cursor_stack(self._cursor_stack)
        self.sync_inventory_view(force=True)
        return self._cursor_stack

    def _take_furnace_output(self, *, shift: bool = False, button: MouseButton = "left") -> ItemStack | None:
        output = self._furnace.output
        if output is None:
            return self._cursor_stack
        remainder: ItemStack | None = None
        if shift and self._inventory_model is not None:
            remainder = self._inventory_model.insert(output)
            if remainder == output:
                self.show_status("Inventory full", 1.0)
                return self._cursor_stack
        elif self._cursor_stack is None:
            amount = math.ceil(output.count / 2) if button == "right" else output.count
            self._cursor_stack = output.with_count(amount)
            remainder = output.with_count(output.count - amount) if amount < output.count else None
        elif (self._cursor_stack.item == output.item
              and self._cursor_stack.damage == output.damage
              and self._cursor_stack.count < item_stack_limit(output.item)):
            amount = min(output.count, item_stack_limit(output.item) - self._cursor_stack.count)
            self._cursor_stack = output.with_count(self._cursor_stack.count + amount)
            remainder = output.with_count(output.count - amount) if amount < output.count else None
        else:
            return self._cursor_stack
        self._furnace.output = remainder
        self._refresh_crafting_output()
        self._paint_crafting_widgets()
        self.set_cursor_stack(self._cursor_stack)
        self.sync_inventory_view(force=True)
        return self._cursor_stack

    def drag_inventory_slots(
        self,
        indices: Iterable[int],
        *,
        mode: Literal["even", "one"] = "even",
    ) -> ItemStack | None:
        return self.drag_slot_targets(
            (SlotTarget("inventory", int(index)) for index in indices),
            mode=mode,
        )

    @staticmethod
    def _coerce_drag_target(target: SlotTarget | int) -> SlotTarget:
        return target if isinstance(target, SlotTarget) else SlotTarget("inventory", int(target))

    def _drag_target_accepts_cursor(self, target: SlotTarget) -> bool:
        cursor = self._cursor_stack
        if cursor is None:
            return False
        if target.kind == "inventory":
            if self._inventory_model is None:
                return False
            current = self._inventory_model.slot(target.index)
        elif target.kind == "crafting":
            if self._chest is not None:
                return False
            if not 0 <= target.index < len(self._crafting_grid):
                return False
            if not self._furnace_slot_accepts(target.index, cursor):
                return False
            current = self._crafting_grid[target.index]
        elif target.kind == "chest" and self._chest is not None and 0 <= target.index < 27:
            if not self._chest.accepts(cursor):
                return False
            current = self._chest.slots[target.index]
        elif target.kind == "trade_input" and self._trade_open and target.index in (0, 1):
            current = self._trade_inputs[target.index]
        else:
            return False
        return current is None or (
            current.item == cursor.item
            and current.damage == cursor.damage
            and current.count < item_stack_limit(cursor.item)
        )

    def drag_slot_targets(
        self,
        targets: Iterable[SlotTarget | int],
        *,
        mode: Literal["even", "one"] = "even",
    ) -> ItemStack | None:
        """Distribute the cursor across inventory and crafting cells."""

        if mode not in {"even", "one"}:
            raise ValueError("Drag mode must be 'even' or 'one'")
        if self._cursor_stack is None:
            return None
        if not self._station_mutation_allowed():
            return self._cursor_stack
        unique = tuple(
            dict.fromkeys(self._coerce_drag_target(target) for target in targets)
        )
        carried: ItemStack | None = self._cursor_stack
        rounds = 1 if mode == "one" else carried.count
        for _ in range(rounds):
            progressed = False
            for target in unique:
                if carried is None:
                    break
                before = carried.count
                if target.kind == "inventory" and self._inventory_model is not None:
                    carried = self._inventory_model.click_slot(
                        target.index, carried, button="right"
                    )
                elif (target.kind == "crafting" and self._chest is None and 0 <= target.index < len(self._crafting_grid)
                      and self._furnace_slot_accepts(target.index, carried)):
                    current, carried = self._click_virtual_stack(
                        self._crafting_grid[target.index], carried, "right"
                    )
                    self._crafting_grid[target.index] = current
                elif (target.kind == "chest" and self._chest is not None and 0 <= target.index < 27
                      and self._chest.accepts(carried)):
                    self._chest.slots[target.index], carried = self._click_virtual_stack(
                        self._chest.slots[target.index], carried, "right")
                elif target.kind == "trade_input" and self._trade_open and target.index in (0, 1):
                    current, carried = self._click_virtual_stack(
                        self._trade_inputs[target.index], carried, "right"
                    )
                    self._trade_inputs[target.index] = current
                after = 0 if carried is None else carried.count
                progressed = progressed or after < before
            if carried is None or not progressed:
                break
        self._cursor_stack = carried
        self._commit_furnace_slots()
        self._refresh_crafting_output()
        self._paint_crafting_widgets()
        self._paint_chest_widgets()
        self.set_cursor_stack(self._cursor_stack)
        self.sync_inventory_view(force=True)
        if self._trade_open:
            self._refresh_trade_view()
        return self._cursor_stack

    def begin_slot_drag(
        self,
        target: SlotTarget | int,
        *,
        mode: Literal["even", "one"] = "even",
    ) -> None:
        if mode not in {"even", "one"}:
            raise ValueError("Drag mode must be 'even' or 'one'")
        self._drag_targets = [self._coerce_drag_target(target)]
        self._drag_mode = mode

    def extend_slot_drag(self, target: SlotTarget | int) -> None:
        slot = self._coerce_drag_target(target)
        if slot not in self._drag_targets:
            self._drag_targets.append(slot)

    def end_slot_drag(self) -> ItemStack | None:
        targets = tuple(self._drag_targets)
        self._drag_targets = []
        return self.drag_slot_targets(targets, mode=self._drag_mode)

    def set_respawn_provider(self, provider: Callable[[], object] | None) -> None:
        self._respawn_provider = provider

    def set_player_projectile_cleanup(
        self,
        cleanup: Callable[[], object] | None,
    ) -> None:
        """Register cleanup for projectiles owned by the dying player."""

        self._player_projectile_cleanup = cleanup

    def set_respawn_point(
        self,
        position_or_state: object,
        dimension: str | None = None,
    ) -> None:
        """Store a bed respawn for the death flow and show concise feedback."""

        state_dimension = getattr(position_or_state, "dimension", dimension)
        if all(hasattr(position_or_state, name) for name in ("x", "y", "z")):
            position = (
                float(getattr(position_or_state, "x")),
                float(getattr(position_or_state, "y")),
                float(getattr(position_or_state, "z")),
            )
        else:
            values = tuple(position_or_state)  # type: ignore[arg-type]
            if len(values) != 3:
                raise ValueError("Respawn position must contain x, y and z")
            position = tuple(float(value) for value in values)
        self._respawn_position = position  # type: ignore[assignment]
        self._respawn_dimension = str(state_dimension) if state_dimension else None
        self.show_status("Respawn point set at the bed", 1.5)

    def set_item_break_handler(self, handler: Callable[[str], None] | None) -> None:
        self._item_break_handler = handler

    def set_selected_block(self, block_id: int) -> None:
        block = BLOCK_TYPES[int(block_id)]
        self.selected_text.text = f"{block.name}  ·  {block.category}"

    def set_hotbar(
        self,
        block_ids: Sequence[int],
        selected_slot: int,
        page: int,
        page_count: int,
        counts: Mapping[str, int] | None = None,
    ) -> None:
        inventory = counts or {}
        cells: list[str] = []
        stacks: list[ItemStack | None] = []
        for slot, block_id in enumerate(block_ids):
            name = BLOCK_TYPES[int(block_id)].name
            short_name = name if len(name) <= 9 else name[:8] + "…"
            item_key = placement_item_key(block_id)
            amount = max(0, int(inventory.get(item_key, 0)))
            cell = f"{slot + 1}:{short_name}×{amount}"
            cells.append(f"[{cell}]" if slot == selected_slot else cell)
            stacks.append(ItemStack(item_key, amount) if amount else None)
        self.hotbar_text.text = "   ".join(cells) + f"    Page {page + 1}/{page_count}"
        padded = tuple((stacks + [None] * self.HOTBAR_SLOT_COUNT)[: self.HOTBAR_SLOT_COUNT])
        self.set_hotbar_stacks(padded, min(int(selected_slot), self.HOTBAR_SLOT_COUNT - 1))

    def set_inventory(self, counts: Mapping[str, int] | PlayerInventory) -> None:
        """Refresh the HUD and the keyboard-operated inventory screen."""

        if callable(getattr(counts, "slot_snapshot", None)):
            self.set_inventory_model(counts)  # type: ignore[arg-type]
            return

        self._inventory_counts = {
            str(item): max(0, int(count))
            for item, count in counts.items()
            if int(count) > 0
        }
        self._sync_tool_indicator()
        self._render_inventory_items()

    def _render_inventory_items(self) -> None:
        ordered = sorted(
            self._inventory_counts.items(),
            key=lambda pair: (pair[0].startswith("block:"), item_display_name(pair[0])),
        )
        page_size = max(1, int(self.INVENTORY_PAGE_SIZE))
        self._inventory_page_count = max(1, math.ceil(len(ordered) / page_size))
        self._inventory_page %= self._inventory_page_count
        start = self._inventory_page * page_size
        visible = ordered[start : start + page_size]
        lines = [
            f"Stacks {self._inventory_page + 1}/{self._inventory_page_count}",
            *(f"{item_display_name(item)}  ×{count}" for item, count in visible),
        ]
        if not visible:
            lines.append("(empty)")
        self.inventory_items_text.text = "\n".join(lines)

    def cycle_inventory_page(self, delta: int) -> int:
        self._inventory_page = (
            self._inventory_page + int(delta)
        ) % max(1, self._inventory_page_count)
        self._render_inventory_items()
        return self._inventory_page

    @property
    def inventory_open(self) -> bool:
        return self._inventory_open

    def show_inventory(
        self,
        opened: bool,
        *,
        crafting_table: bool = False,
        furnace: bool = False,
        furnace_state: FurnaceState | None = None,
        chest_state: ChestState | None = None,
        chest_title: str = "Chest",
    ) -> None:
        next_open = bool(opened)
        next_table = bool(crafting_table and next_open)
        next_furnace = bool(furnace and next_open)
        next_chest = chest_state if next_open else None
        switching_station = (next_chest is not self._chest
                             or (furnace_state is not None and furnace_state is not self._furnace))
        leaving_table = self._crafting_table_mode and not next_table
        leaving_furnace = self._furnace_mode and not next_furnace
        entering_furnace = next_furnace and not self._furnace_mode
        if not next_open or leaving_table or leaving_furnace or entering_furnace or switching_station:
            self.recover_transient_stacks()
        if self._furnace_persistent and (not next_furnace or switching_station):
            self._furnace = FurnaceState()
            self._furnace_persistent = False
            self._crafting_grid = [None] * (self._crafting_width * self._crafting_height)
        self._inventory_open = next_open
        self._crafting_table_mode = next_table
        self._furnace_mode = next_furnace
        self._chest = next_chest
        self._chest_title = str(chest_title)
        if self._inventory_open:
            self.hide_villager_trade()
        desired_size = 3 if self._crafting_table_mode else 2
        if desired_size != self._crafting_width:
            self._resize_crafting_grid(desired_size)
        if next_furnace and furnace_state is not None:
            self._furnace = furnace_state
            self._furnace_persistent = True
            self._crafting_grid = [furnace_state.input, furnace_state.fuel, None, None]
        self.inventory_layer.enabled = self._inventory_open
        panel_texture_name = (("shulker_box" if self._chest.kind == "shulker_box" else "chest") if self._chest is not None else "furnace" if self._furnace_mode
                              else "crafting_table" if self._crafting_table_mode else "inventory")
        self.inventory_panel.texture = self.gui_textures.get(panel_texture_name)
        shulker = self._chest is not None and self._chest.kind == "shulker_box"
        if self._chest is not None and not shulker:
            # The chest panel fills its own 176 x 168 image. Other inventories
            # use the shared padded canvas.
            self.inventory_panel.scale = (176 * self._GUI_PIXEL, 168 * self._GUI_PIXEL)
            self.inventory_panel.texture_scale = (1, 1)
            self.inventory_panel.texture_offset = (0, 0)
        else:
            self.inventory_panel.scale = self._inventory_panel_scale()
            self.inventory_panel.texture_scale, self.inventory_panel.texture_offset = self._inventory_texture_window()
        for widget, position in zip(self.chest_widgets, self._chest_slot_positions(shulker=shulker)):
            self._move_slot_widget(widget, position)
        self.inventory_panel.color = (
            color.rgba32(255, 255, 255, 255)
            if self.inventory_panel.texture is not None
            else color.rgba32(24, 24, 24, 242)
        )
        self.inventory_panel.enabled = self._inventory_open
        preview_visible = (
            self._inventory_open
            and not self._crafting_table_mode
            and not self._furnace_mode
            and self._chest is None
        )
        self.player_preview_background.enabled = preview_visible
        for part in self.player_preview_parts:
            part.enabled = preview_visible and self.player_skin_texture is not None
        self.player_armor_preview.set_visible(preview_visible)
        self.inventory_title.enabled = (
            self._inventory_open and self._inventory_model is None
        )
        self.inventory_items_text.enabled = (
            self._inventory_open and self._inventory_model is None
        )
        self.recipe_title.enabled = self._inventory_open
        self.recipe_text.enabled = (
            self._inventory_open and self._selected_recipe is not None and not self._furnace_mode and self._chest is None
        )
        self.inventory_hint.enabled = self._inventory_open
        self.inventory_hint.text = (
            "Place material above and fuel below · 10 seconds per item\n"
            "Shift-click to move · Click the result or press C · E to close"
            if self._furnace_mode
            else "Left-click to pick up or swap  ·  Right-click to split or place one  ·  "
            "Shift-click to move  ·  Drag to distribute  ·  E to close"
        )
        self._render_inventory_items()
        self.inventory_title.text = "Inventory"
        self.inventory_title.position = (*self._gui_rect_center(8, 72, 0, 0), 0.02)
        self.inventory_title.enabled = self._inventory_open and (self._chest is not None or self._furnace_mode or self._inventory_model is None)
        self.recipe_title.position = (
            (*self._gui_rect_center(68, 6, 0, 0), 0.02) if self._furnace_mode
            else (0.025, 0.251, 0.02)
        )
        if self._chest is not None:
            self.recipe_title.text = self._chest_title
            self.recipe_title.position = (*self._gui_rect_center(8, 5, 0, 0), 0.02)
            self.inventory_title.position = (*self._gui_rect_center(8, 72 if shulker else 73, 0, 0), 0.02)
        elif self._furnace_mode:
            self.recipe_title.text = "Furnace"
        elif self._crafting_table_mode:
            self.recipe_title.text = "Crafting Table"
        else:
            # A station title must never leak into the normal 2x2 inventory.
            # Interaction refreshes the selected recipe immediately afterwards
            # and set_recipe() then replaces this with its Recipe n/N title.
            self.recipe_title.text = "Crafting 2×2"
        self.sync_inventory_view(force=True)
        if self._inventory_model is None:
            for widget in self.inventory_widgets:
                self._paint_slot_widget(
                    widget, widget.stack, visible=False
                )
            for widget in self.equipment_widgets.values():
                self._paint_slot_widget(widget, widget.stack, visible=False)
        else:
            values = self._inventory_model.slot_snapshot()
            selected = self._inventory_model.selected_hotbar_slot
            for index, (widget, stack) in enumerate(
                zip(self.inventory_widgets, values)
            ):
                self._paint_slot_widget(
                    widget,
                    stack,
                    visible=self._inventory_open,
                    selected=index == selected and index < 9,
                )
            equipment_visible = (
                self._inventory_open
                and not self._crafting_table_mode
                and not self._furnace_mode
                and self._chest is None
            )
            for armor_slot, widget in self.equipment_widgets.items():
                self._paint_slot_widget(
                    widget,
                    self._inventory_model.equipment_slot(armor_slot),
                    visible=equipment_visible,
                )
        self._refresh_crafting_output()
        self._paint_crafting_widgets()
        self._paint_chest_widgets()
        self.set_cursor_stack(self._cursor_stack)
        self._apply_modal_visibility()

    def _resize_crafting_grid(self, size: int) -> None:
        desired = int(size)
        if desired not in {2, 3} or desired == self._crafting_width:
            return
        old_width = self._crafting_width
        old = list(self._crafting_grid)
        if desired == 3 and old_width == 2:
            expanded: list[ItemStack | None] = [None] * 9
            for row in range(2):
                for column in range(2):
                    expanded[row * 3 + column] = old[row * 2 + column]
            self._crafting_grid = expanded
            self._crafting_width = self._crafting_height = 3
        elif desired == 2 and old_width == 3:
            # A table grid and its cursor are one temporary ownership domain.
            # Never hide five cells or strand the cursor during a 3x3 -> 2x2
            # transition: return/drop every stack before resizing.
            self.recover_transient_stacks()
            self._crafting_grid = [None] * 4
            self._crafting_width = self._crafting_height = 2
        self._refresh_crafting_output()

    def set_recipe(
        self,
        recipe: CraftingRecipe,
        index: int,
        total: int,
        *,
        can_craft: bool,
        table_access: bool,
        furnace_access: bool = False,
    ) -> None:
        self._selected_recipe = recipe
        self._refresh_crafting_output()
        self._paint_crafting_widgets()
        if self._chest is not None:
            self.recipe_title.text = self._chest_title
            self.recipe_text.enabled = False
            return
        if self._furnace_mode:
            self.recipe_title.text = "Furnace"
            self.recipe_text.enabled = False
            return
        requirement = recipe_ingredients_text(recipe)
        station_note = ""
        if recipe.requires_table and not table_access:
            station_note = " (RMB on Crafting Table)"
        elif recipe.requires_furnace and not furnace_access:
            station_note = " (RMB on Furnace)"
        grid_ready = self._crafting_output == recipe.output
        state = (
            "Grid ready"
            if grid_ready
            else "Place ingredients in grid"
            if can_craft
            else "Missing ingredients"
        )
        if recipe.requires_table and not table_access:
            state = "Crafting Table required"
        elif recipe.requires_furnace and not furnace_access:
            state = "Furnace required"
        self.recipe_title.text = (
            "Furnace · Smelting" if self._furnace_mode
            else f"Recipe {index + 1}/{max(1, total)}"
        )
        self.recipe_text.text = (
            f"{recipe.display_name} · {requirement} -> "
            f"{recipe.output.display_name} ×{recipe.output.count}\n"
            f"{state}{station_note}"
        )
        self.recipe_text.enabled = self._inventory_open
        self.recipe_text.color = (
            color.rgba32(176, 255, 176, 245)
            if grid_ready
            else color.rgba32(255, 200, 160, 245)
        )

    @property
    def trade_open(self) -> bool:
        return self._trade_open

    @staticmethod
    def _trade_uses_for(uses: object, offer: object) -> int:
        key = str(getattr(offer, "key", ""))
        if isinstance(uses, Mapping):
            return max(0, int(uses.get(key, 0)))
        getter = getattr(uses, "uses_for", None)
        if callable(getter):
            return max(0, int(getter(offer)))
        return 0

    def show_villager_trade(
        self,
        profile: object,
        offers: Sequence[object] = (),
        uses: object | None = None,
        callback: Callable[[object], object] | None = None,
        *,
        opened: bool = True,
        preview_callback: Callable[..., object] | None = None,
    ) -> None:
        """Open the native merchant modal without spending any trade items.

        Rows select/autofill the two real payment slots. Only taking the
        result invokes the stock- and vendor-validated transaction callback.
        Refreshing the same villager preserves payment/cursor ownership.
        """

        if not opened:
            self.hide_villager_trade()
            return
        if self._trade_committing:
            return
        previous_id = getattr(self._trade_profile, "villager_id", None)
        current_id = getattr(profile, "villager_id", None)
        same_profile = self._trade_open and (
            profile is self._trade_profile
            or (current_id is not None and current_id == previous_id)
        )
        if self._trade_open and not same_profile:
            self.hide_villager_trade()
        if self._inventory_open:
            self.show_inventory(False)
        profession = getattr(profile, "profession", profile)
        visible_offers = tuple(offers) or tuple(getattr(profession, "offers", ()))
        self._trade_open = True
        self._trade_profile = profile
        selected_key = (
            getattr(self._trade_offers[self._trade_selected_index], "key", "")
            if same_profile and 0 <= self._trade_selected_index < len(self._trade_offers) else ""
        )
        self._trade_offers = visible_offers
        self._trade_uses = {str(getattr(offer, "key", "")): self._trade_uses_for(uses, offer)
                            for offer in visible_offers}
        self._trade_callback = callback
        self._trade_preview_callback = preview_callback
        self._trade_selected_index = next((
            index for index, offer in enumerate(visible_offers)
            if selected_key and getattr(offer, "key", "") == selected_key
        ), 0 if visible_offers else -1)
        if not same_profile:
            self._trade_scroll = 0
        profession_name = str(
            getattr(profession, "display_name", getattr(profession, "key", "Villager"))
        )
        self.trade_title.text = (f"{profession_name} · upset"
                                 if self._trade_price_level else profession_name)
        self.trade_layer.enabled = True
        self.trade_panel.enabled = True
        self.trade_title.enabled = True
        self.trade_hint.enabled = True
        self.trade_list_title.enabled = True
        self.trade_inventory_title.enabled = True
        self.trade_detail.enabled = True
        self.trade_stock.enabled = True
        self.inventory_layer.enabled = True
        for widget, position in zip(self.inventory_widgets, self._trade_inventory_positions()):
            self._move_slot_widget(widget, position)
        self.sync_inventory_view(force=True)
        self._refresh_trade_view()
        self.set_cursor_stack(self._cursor_stack)
        self._apply_modal_visibility()

    def set_villager_price_level(self, level: int) -> None:
        self._trade_price_level = max(0, min(4, int(level)))

    def _refresh_trade_view(self) -> None:
        if not self._trade_open:
            return
        self._trade_scroll = max(0, min(self._trade_scroll, max(0, len(self._trade_offers) - 7)))
        for index, (row, label) in enumerate(zip(self.trade_rows, self.trade_texts)):
            offer_index = self._trade_scroll + index
            if offer_index >= len(self._trade_offers):
                row.enabled = False
                label.enabled = False
                label.text = ""
                self.trade_offer_arrows[index].enabled = False
                for widget in self.trade_offer_widgets[index]:
                    self._hide_slot_widget(widget)
                continue
            offer = self._trade_offers[offer_index]
            used = self._trade_uses_for(self._trade_uses, offer)
            maximum = max(1, int(getattr(offer, "max_uses", 1)))
            sold_out = used >= maximum
            label.text = str(getattr(offer, "display_name", "Trade"))
            # The native list communicates offers with item/count icons;
            # the complete selected offer name is readable above the panel.
            label.enabled = False
            row.slot_target = SlotTarget("trade", offer_index)
            row.texture = self.gui_textures.get(
                "merchant_offer_disabled" if sold_out
                else "merchant_offer_highlighted" if offer_index == self._trade_selected_index
                else "merchant_offer"
            )
            row.color = color.rgba32(255, 255, 255, 255)
            row.enabled = True
            costs = tuple(getattr(offer, "costs", ()))
            output = getattr(offer, "output", None)
            stacks = [self._trade_item_stack(value) for value in costs[:2]]
            stacks += [None] * (2 - len(stacks))
            stacks.append(self._trade_item_stack(output))
            for widget, stack in zip(self.trade_offer_widgets[index], stacks):
                self._paint_slot_widget(widget, stack, visible=True)
                widget.icon.color = (color.rgba32(155, 155, 155, 255) if sold_out
                                     else color.rgba32(255, 255, 255, 255))
            self.trade_offer_arrows[index].enabled = True
        count = max(0, len(self._trade_offers) - 7)
        scroll_y = 18 + (113 * self._trade_scroll / count if count else 0)
        self.trade_scrollbar.position = (*self._trade_rect_center(94, scroll_y, 6, 27), 0.04)
        self.trade_scrollbar.texture = self.gui_textures.get(
            "merchant_scrollbar" if count else "merchant_scrollbar_disabled"
        )
        self.trade_scrollbar.enabled = True
        offer = self._selected_trade_offer()
        self._trade_preview = self._preview_trade(offer) if offer is not None else {}
        self._clear_obsolete_trade_rejection(offer)
        if offer is not None:
            used = int(self._trade_preview.get("uses", self._trade_uses_for(self._trade_uses, offer)))
            self._trade_uses[str(getattr(offer, "key", ""))] = used
            maximum = int(getattr(offer, "max_uses", 1))
            sold_out = used >= maximum
            self.trade_detail.text = str(getattr(offer, "display_name", "Trade"))
            remaining = max(0, maximum - used)
            preview_code = str(self._trade_preview.get("code", ""))
            self.trade_stock.text = (
                "Sold out" if sold_out
                else f"Payment needed · {remaining} left" if preview_code == "missing_items"
                else f"Cursor stack full · {remaining} left" if preview_code == "cursor_full"
                else f"{remaining} available"
            )
            self.trade_stock.color = (color.rgba32(145, 58, 40, 255) if sold_out
                                     else color.rgba32(62, 62, 62, 255))
            self.trade_unavailable.enabled = sold_out
        else:
            self.trade_detail.text = "No trade offers"
            self.trade_stock.text = ""
            self.trade_unavailable.enabled = False
        for widget, stack in zip(self.trade_input_widgets, self._trade_inputs):
            self._paint_slot_widget(widget, stack, visible=True)
        show_result = (self._trade_preview.get("ready")
                       or self._trade_preview.get("code") in {"cursor_full", "inventory_full"})
        result = self._trade_preview.get("output") if show_result else None
        self._paint_slot_widget(self.trade_output_widget,
                                result if isinstance(result, ItemStack) else None, visible=True)

    def _clear_obsolete_trade_rejection(self, offer: object | None) -> None:
        rejection = self._trade_rejection
        if rejection is None:
            return
        offer_key, code, shift = rejection
        if offer is not None and str(getattr(offer, "key", "")) == offer_key:
            # A full-inventory rejection belongs to Shift's destination. The
            # normal cursor preview may already be ready while Shift is not.
            current = self._preview_trade(offer, shift=True) if shift else self._trade_preview
            if not current.get("ready") and str(current.get("code", "")) == code:
                return
        self._trade_rejection = None
        self._status_remaining = 0.0
        self.status_text.text = self.modal_status_text.text = ""
        self.status_text.color = color.rgba32(255, 255, 255, 0)
        self.modal_status_text.color = color.rgba32(255, 244, 188, 0)
        self.modal_status_text.enabled = False

    @staticmethod
    def _trade_item_stack(value: object | None) -> ItemStack | None:
        if value is None:
            return None
        try:
            return ItemStack(str(getattr(value, "item")), int(getattr(value, "count", 1)),
                             int(getattr(value, "damage", 0)), getattr(value, "contents", None))
        except (AttributeError, TypeError, ValueError):
            return None

    def _selected_trade_offer(self) -> object | None:
        if self._trade_open and 0 <= self._trade_selected_index < len(self._trade_offers):
            return self._trade_offers[self._trade_selected_index]
        return None

    def _preview_trade(self, offer: object, *, shift: bool = False) -> dict[str, object]:
        if self._trade_preview_callback is not None:
            result = self._trade_preview_callback(
                offer, payment_slots=tuple(self._trade_inputs),
                cursor_stack=self._cursor_stack, shift=shift,
            )
            return dict(result) if isinstance(result, Mapping) else {"ready": False}
        costs = {str(cost.item): int(cost.count) for cost in getattr(offer, "costs", ())}
        available: dict[str, int] = {}
        for stack in self._trade_inputs:
            if stack is not None:
                available[stack.item] = available.get(stack.item, 0) + stack.count
        used = self._trade_uses_for(self._trade_uses, offer)
        maximum = int(getattr(offer, "max_uses", 1))
        ready = bool(costs) and used < maximum and not set(available).difference(costs) and all(
            available.get(item, 0) >= amount for item, amount in costs.items()
        )
        return {"ready": ready, "uses": used, "max_uses": maximum,
                "output": self._trade_item_stack(getattr(offer, "output", None)),
                "message": "Not enough items to trade" if not ready else ""}

    def hide_villager_trade(self) -> None:
        if self._trade_committing:
            return
        was_open = self._trade_open
        self._trade_open = False
        if was_open:
            self.recover_transient_stacks()
        self.trade_layer.enabled = False
        self.trade_panel.enabled = False
        self.trade_title.enabled = False
        self.trade_hint.enabled = False
        self.trade_list_title.enabled = False
        self.trade_inventory_title.enabled = False
        self.trade_detail.enabled = False
        self.trade_stock.enabled = False
        self.trade_unavailable.enabled = False
        self.trade_scrollbar.enabled = False
        for row, label in zip(self.trade_rows, self.trade_texts):
            row.enabled = False
            label.enabled = False
        for widget in (*self.trade_input_widgets, self.trade_output_widget,
                       *(widget for group in self.trade_offer_widgets for widget in group)):
            self._hide_slot_widget(widget)
        for arrow in self.trade_offer_arrows:
            arrow.enabled = False
        for widget, position in zip(self.inventory_widgets, self._inventory_slot_positions()):
            self._move_slot_widget(widget, position)
            if not self._inventory_open:
                self._hide_slot_widget(widget)
        self.inventory_layer.enabled = self._inventory_open
        self._trade_selected_index = -1
        self._trade_preview = {}
        self._trade_rejection = None
        self._apply_modal_visibility()

    def select_villager_trade(self, index: int) -> object | None:
        slot = int(index)
        if self._trade_committing or not self._trade_open or not 0 <= slot < len(self._trade_offers):
            return None
        offer = self._trade_offers[slot]
        self._trade_selected_index = slot
        if slot < self._trade_scroll:
            self._trade_scroll = slot
        elif slot >= self._trade_scroll + 7:
            self._trade_scroll = slot - 6
        inventory = self._inventory_model
        if inventory is not None:
            # Changing offers never drops paid items. Any remainder that
            # cannot fit back in inventory stays in its real payment slot.
            self._trade_inputs = [inventory.insert(stack) if stack is not None else None
                                  for stack in self._trade_inputs]
            if self._trade_uses_for(self._trade_uses, offer) < int(getattr(offer, "max_uses", 1)):
                for index, cost in enumerate(tuple(getattr(offer, "costs", ()))[:2]):
                    current = self._trade_inputs[index]
                    if current is not None and current.item != cost.item:
                        continue
                    for inventory_slot, stack in enumerate(inventory.slot_snapshot()):
                        if stack is not None and stack.item == cost.item:
                            self._move_inventory_to_trade(inventory_slot, index)
        self.sync_inventory_view(force=True)
        self._refresh_trade_view()
        return offer

    def select_visible_villager_trade(self, index: int) -> object | None:
        return self.select_villager_trade(self._trade_scroll + int(index)) if 0 <= int(index) < 7 else None

    def cycle_villager_trade(self, delta: int) -> int:
        self._trade_scroll = max(0, min(self._trade_scroll + int(delta), max(0, len(self._trade_offers) - 7)))
        self._refresh_trade_view()
        return self._trade_scroll

    def _move_inventory_to_trade(self, inventory_slot: int, payment_slot: int) -> bool:
        inventory = self._inventory_model
        if inventory is None:
            return False
        stack = inventory.slot(inventory_slot)
        current = self._trade_inputs[payment_slot]
        if stack is None or (current is not None and (current.item, current.damage) != (stack.item, stack.damage)):
            return False
        amount = min(stack.count, item_stack_limit(stack.item) - (current.count if current else 0))
        if amount <= 0:
            return False
        extracted = inventory.extract_slot(inventory_slot, amount)
        self._trade_inputs[payment_slot] = extracted.with_count(amount + (current.count if current else 0))
        return True

    def _shift_inventory_to_trade(self, slot: int, stack: ItemStack) -> bool:
        offer = self._selected_trade_offer()
        if offer is None:
            return False
        for index, cost in enumerate(tuple(getattr(offer, "costs", ()))[:2]):
            if stack.item == cost.item:
                self._move_inventory_to_trade(slot, index)
                self._refresh_trade_view()
                return True
        return False

    def click_trade_input(self, index: int, *, button: MouseButton = "left",
                          shift: bool = False) -> ItemStack | None:
        slot = int(index)
        if not self._trade_open or self._trade_committing or slot not in (0, 1):
            return self._cursor_stack
        if shift and self._inventory_model is not None:
            stack = self._trade_inputs[slot]
            if stack is not None:
                self._trade_inputs[slot] = self._inventory_model.insert(stack)
        else:
            self._trade_inputs[slot], self._cursor_stack = self._click_virtual_stack(
                self._trade_inputs[slot], self._cursor_stack, button,
            )
        self.set_cursor_stack(self._cursor_stack)
        self.sync_inventory_view(force=True)
        self._refresh_trade_view()
        return self._cursor_stack

    def take_villager_trade_output(self, *, shift: bool = False) -> ItemStack | None:
        offer = self._selected_trade_offer()
        if self._trade_committing or offer is None or self._trade_callback is None:
            return self._cursor_stack
        preview = self._preview_trade(offer, shift=shift)
        if not preview.get("ready"):
            self.show_status(str(preview.get("message", "Trade unavailable")), 1.2)
            self._trade_rejection = (
                str(getattr(offer, "key", "")), str(preview.get("code", "")), bool(shift),
            )
            self._refresh_trade_view()
            return self._cursor_stack
        self._trade_committing = True
        try:
            result = self._trade_callback(
                offer, payment_slots=tuple(self._trade_inputs),
                cursor_stack=self._cursor_stack, shift=shift,
            )
            if isinstance(result, Mapping) and result.get("success"):
                self._trade_inputs = list(result["inputs"])
                self._cursor_stack = result.get("cursor_stack")
                key = str(getattr(offer, "key", ""))
                self._trade_uses[key] = self._trade_uses_for(self._trade_uses, offer) + 1
            message = str(result.get("message", "")) if isinstance(result, Mapping) else ""
            success = isinstance(result, Mapping) and result.get("success")
            self.show_status(message or ("Trade complete" if success else "Trade unavailable"), 1.2)
        finally:
            self._trade_committing = False
        self.set_cursor_stack(self._cursor_stack)
        self.sync_inventory_view(force=True)
        self._refresh_trade_view()
        return self._cursor_stack

    def set_fire_state(self, burning: bool, remaining: float = 0.0) -> None:
        """Player fire-state observer compatible with VoxelPlayer's hook."""

        self._fire_active = bool(burning)
        self._fire_remaining = max(0.0, float(remaining))
        if self._fire_active:
            self._apply_fire_frame(self._fire_frame)
        else:
            self._fire_elapsed = 0.0
            self._fire_frame = 0
        for overlay in self.fire_overlays:
            overlay.enabled = self._fire_active

    def _fire_texture(self, path: Path) -> Texture:
        texture = self._fire_texture_cache.get(path)
        if texture is None:
            texture = Texture(str(path), filtering="nearest")
            self._fire_texture_cache[path] = texture
        return texture

    def _apply_fire_frame(self, frame: int) -> None:
        for overlay, layer in zip(self.fire_overlays, ("fire_0", "fire_1")):
            paths = self._fire_texture_paths.get(layer, ())
            overlay.texture = self._fire_texture(paths[frame % len(paths)]) if paths else None
            overlay.color = (
                color.rgba32(255, 255, 255, 205)
                if paths
                else color.rgba32(255, 122, 34, 185)
            )

    def set_mining_progress(
        self,
        block_id: int,
        progress: float,
        duration: float,
    ) -> None:
        block = BLOCK_TYPES[int(block_id)]
        percent = max(0, min(100, round(float(progress) * 100)))
        self.target_text.text = f"{block.name}  {percent}% · {duration:.2f}s"
        self.target_text.color = color.rgba32(255, 238, 164, 245)

    def show_chest_loot(
        self,
        title: str,
        stacks: Sequence[ItemStack],
        duration: float = 3.2,
    ) -> None:
        """Show the real item stacks received from a generated chest."""

        visible = tuple(stacks[: len(self.loot_icons)])
        self._loot_remaining = max(0.4, float(duration))
        self.loot_panel.enabled = True
        self.loot_title.enabled = True
        self.loot_title.text = str(title)
        for index, (icon, count_text) in enumerate(
            zip(self.loot_icons, self.loot_counts)
        ):
            if index >= len(visible):
                icon.enabled = False
                count_text.enabled = False
                count_text.text = ""
                continue
            stack = visible[index]
            texture = self.item_textures.get(stack.item)
            icon.texture = texture
            icon.enabled = texture is not None
            count_text.enabled = True
            count_text.text = f"x{stack.count}"

        if stacks:
            summary = ", ".join(
                f"{stack.display_name} x{stack.count}" for stack in stacks
            )
            self.show_status(summary, duration)
        else:
            self.show_status("The chest is empty", min(duration, 1.2))

    def hide_chest_loot(self) -> None:
        self._loot_remaining = 0.0
        self.loot_panel.enabled = False
        self.loot_title.enabled = False
        for icon, count_text in zip(self.loot_icons, self.loot_counts):
            icon.enabled = False
            count_text.enabled = False

    def set_target_block(self, block_id: int) -> None:
        block = BLOCK_TYPES[int(block_id)]
        self.target_text.text = block.name
        self.target_text.color = color.rgba32(255, 255, 255, 220)
        self.crosshair.color = color.rgba32(255, 255, 255, 255)

    def set_target_mob(self, display_name: str, health: int, max_health: int) -> None:
        self.target_text.text = f"{display_name}  {max(0, health)}/{max_health} HP"
        self.target_text.color = color.rgba32(255, 205, 128, 245)
        self.crosshair.color = color.rgba32(255, 255, 255, 255)

    def clear_target(self) -> None:
        self.target_text.text = ""
        self.crosshair.color = color.rgba32(255, 255, 255, 255)

    def show_status(self, message: str, duration: float = 1.7) -> None:
        # Any new global message owns its own lifetime. Trade refreshes may
        # clear only the rejection explicitly tagged after show_status returns.
        self._trade_rejection = None
        text = str(message)
        self.status_text.text = text
        self.modal_status_text.text = text
        self._status_remaining = max(0.1, float(duration))
        self.status_text.color = color.rgba32(255, 255, 255, 245)
        self.modal_status_text.color = color.rgba32(255, 244, 188, 245)
        self._apply_modal_visibility()

    @property
    def health(self) -> int:
        """The player's HP is the source of truth; the HUD is only a view."""

        try:
            return int(getattr(self.player, "health"))
        except (AttributeError, TypeError, ValueError):
            return int(self._health)

    @health.setter
    def health(self, value: int) -> None:
        self._health = max(0, min(self.max_health, int(value)))
        if hasattr(self, "player"):
            try:
                self.player.health = self._health
            except Exception:
                pass

    @property
    def max_health(self) -> int:
        try:
            return max(1, int(getattr(self.player, "max_health")))
        except (AttributeError, TypeError, ValueError):
            return self.MAX_HEALTH

    def take_damage(
        self,
        amount: int | float,
        *,
        source: str = "",
        bypass_armor: bool = False,
    ) -> int:
        damage = max(0, int(math.ceil(float(amount))))
        if damage <= 0:
            return 0
        inventory = getattr(self, "_inventory_model", None)
        absorbed = 0
        broken: tuple[str, ...] = ()
        if inventory is not None:
            result = inventory.resolve_damage(damage, bypass_armor=bypass_armor or source == "void")
            damage = int(result.final_damage)
            absorbed = int(result.absorbed_damage)
            broken = tuple(result.broken_items)
            self.sync_inventory_view(force=True)
        for item in broken:
            if self._item_break_handler is not None:
                self._item_break_handler(item)
            self.show_status(f"{item_display_name(item)} broke", 1.4)
        self.health = max(0, self.health - damage)
        self._update_health_text()
        suffix = f" from {source}" if source else ""
        if self.health > 0:
            armor_note = f" · Armor -{absorbed}" if absorbed else ""
            self.show_status(f"-{damage} HP{suffix}{armor_note}", 0.95)
            return damage

        destination = self._respawn_destination()
        self._respawn_bed_requested = destination.uses_bed
        if self._inventory_open and (self._chest is not None or self._furnace_persistent):
            self.show_inventory(False)
        self.show_status("You died. Respawning…", 2.5)
        clear_projectiles = getattr(
            getattr(self, "mob_manager", None),
            "clear_projectiles",
            None,
        )
        if callable(clear_projectiles):
            clear_projectiles()
        player_projectile_cleanup = getattr(
            self,
            "_player_projectile_cleanup",
            None,
        )
        if callable(player_projectile_cleanup):
            player_projectile_cleanup()
        # Clear the screen effect before health and movement resume.  The
        # player hook owns its lava/fire clocks; the direct UI reset is a safe
        # fallback for lightweight test players and third-party controllers.
        self.set_fire_state(False)
        reset_after_respawn = getattr(self.player, "reset_after_respawn", None)
        if callable(reset_after_respawn):
            reset_after_respawn()
        self.health = self.max_health
        self._update_health_text()
        if not callable(reset_after_respawn):
            self.player.vertical_velocity = 0.0
            self.player.grounded = False
            if hasattr(self.player, "fall_distance"):
                self.player.fall_distance = 0.0
            if hasattr(self.player, "_fall_cushioned"):
                self.player._fall_cushioned = False
        respawner = getattr(self.world, "begin_player_respawn", None)
        scheduled = False
        if callable(respawner):
            scheduled = bool(
                respawner(
                    destination.dimension,
                    bed_position=(
                        destination.position if destination.uses_bed else None
                    ),
                    on_resolved=self._on_player_respawn_resolved,
                )
            )
        if not scheduled:
            # Lightweight test worlds and third-party world implementations
            # may not expose the streamed respawn coordinator.  Never place a
            # player at coordinates from a different still-inactive dimension.
            if destination.dimension == str(getattr(self.world, "dimension", "")):
                self.player.position = destination.position
                used_bed = destination.uses_bed
            else:
                self.player.position = self.world.spawn_position()
                used_bed = False
            self._on_player_respawn_resolved(used_bed, tuple(self.player.position))
        return damage

    def _on_player_respawn_resolved(
        self,
        used_bed: bool | None,
        _position: tuple[float, float, float],
    ) -> None:
        if used_bed is None:
            self.show_status(
                "Respawn blocked. Could not find a safe place to stand.",
                3.5,
            )
        elif used_bed:
            self.show_status("You died. Respawned at your bed.", 2.5)
        elif self._respawn_bed_requested:
            self.show_status(
                "Your bed is missing or blocked. Respawned at the world spawn.",
                2.5,
            )
        else:
            self.show_status("You died. Respawned at the world spawn.", 2.5)
        self._respawn_bed_requested = False

    def _respawn_destination(self) -> RespawnDestination:
        current_dimension = str(getattr(self.world, "dimension", "overworld"))
        fallback_dimension = "overworld" if current_dimension == "end" else current_dimension
        dimension_spawn = getattr(self.world, "dimension_spawn_position", None)
        fallback_position = (dimension_spawn(fallback_dimension) if callable(dimension_spawn)
                             else self.world.spawn_position())
        provider = getattr(self, "_respawn_provider", None)
        value = provider() if callable(provider) else None
        if value is not None:
            if all(hasattr(value, name) for name in ("x", "y", "z")):
                value_dimension = getattr(value, "dimension", None)
                return RespawnDestination(
                    str(value_dimension or current_dimension),
                    (
                        float(getattr(value, "x")),
                        float(getattr(value, "y")),
                        float(getattr(value, "z")),
                    ),
                    value_dimension is not None,
                )
            else:
                try:
                    coordinates = tuple(value)
                except TypeError:
                    coordinates = ()
                if len(coordinates) == 3:
                    return RespawnDestination(
                        fallback_dimension,
                        tuple(float(component) for component in (fallback_position if current_dimension == "end" else coordinates)),
                        False,
                    )
        position = getattr(self, "_respawn_position", None)
        dimension = getattr(self, "_respawn_dimension", None)
        if position is not None:
            return RespawnDestination(
                str(dimension or current_dimension),
                tuple(float(component) for component in position),
                True,
            )
        return RespawnDestination(
            fallback_dimension,
            tuple(float(component) for component in fallback_position),
            False,
        )

    def heal(self, amount: int) -> int:
        before = self.health
        self.health = min(self.max_health, before + max(0, int(amount)))
        self._update_health_text()
        return self.health - before

    def _update_health_text(self) -> None:
        visible_health = max(0, min(self.max_health, self.health))
        full = visible_health // 2
        half = visible_health & 1
        self.health_text.text = f"HP {visible_health:02d}/{self.max_health:02d}"
        for index, icon in enumerate(self.heart_icons):
            if index < full:
                icon.texture = self.heart_textures["full"]
            elif index == full and half:
                icon.texture = self.heart_textures["half"]
            else:
                icon.texture = self.heart_textures["empty"]
        self._displayed_health = self.health

    def input(self, key: str) -> None:
        if key in {"left mouse up", "right mouse up"}:
            released: MouseButton = "right" if key.startswith("right") else "left"
            if self._pointer_drag_button == released:
                self._pointer_drag_button = None
                self.end_slot_drag()
                return
        if key in {"left mouse down", "right mouse down"} and (
            self._inventory_open or self._trade_open
        ):
            target = self._slot_target_for_pointer()
            if target is not None:
                button: MouseButton = "right" if key.startswith("right") else "left"
                if (
                    self._slot_action_handler is None
                    and target.kind in {"inventory", "crafting", "chest", "trade_input"}
                    and self._drag_target_accepts_cursor(target)
                ):
                    self.begin_slot_drag(
                        target,
                        mode="one" if button == "right" else "even",
                    )
                    self._pointer_drag_button = button
                    return
                self.handle_slot_action(
                    target,
                    button=button,
                    shift=bool(held_keys["shift"]),
                )
                return
        if key == "f1":
            self._help_requested = not self._help_requested
            self.help_text.enabled = (
                self._help_requested and self._gameplay_hud_visible()
            )
        elif key == "f3":
            self._debug_enabled = not self._debug_enabled
            self.debug_text.enabled = (
                self._debug_enabled and self._gameplay_hud_visible()
            )
        elif key == "f4" and self.atmosphere is not None:
            self.atmosphere.advance_time(0.125)
            self.show_status(f"Time of day: {self.atmosphere.time_label}")
        elif key == "f6":
            cycle = getattr(self.world, "cycle_render_distance", None)
            if callable(cycle):
                result = cycle()
                distance = (
                    result
                    if isinstance(result, (int, float))
                    else getattr(self.world, "render_distance", "?")
                )
                self.show_status(f"Render distance: {distance} chunks", 1.4)
            else:
                self.show_status("Render-distance control is unavailable", 1.2)

    def update(self) -> None:
        self._update_hud_layout()
        self._update_crosshair_visibility()
        dt = max(0.0, min(float(time.dt), 0.25))
        self._update_furnace(dt)
        self.sync_inventory_view()
        if (self._inventory_open or self._trade_open) and self._cursor_stack is not None:
            pointer = self._pointer_position()
            if pointer is not None:
                try:
                    self.set_cursor_stack(self._cursor_stack, pointer)
                except (TypeError, ValueError):
                    pass
            if self._pointer_drag_button is not None:
                hovered = self._slot_target_for_pointer()
                if (
                    hovered is not None
                    and hovered.kind in {"inventory", "crafting", "chest", "trade_input"}
                    and self._drag_target_accepts_cursor(hovered)
                ):
                    self.extend_slot_drag(hovered)
        if self._fire_active:
            self._fire_elapsed += dt
            self._fire_remaining = max(0.0, self._fire_remaining - dt)
            if self._fire_elapsed >= 0.08:
                self._fire_elapsed %= 0.08
                self._fire_frame += 1
                self._apply_fire_frame(self._fire_frame)
        self.loading_text.enabled = (
            self._gameplay_hud_visible() and not self.player.movement_ready
        )
        if self._displayed_health != self.health:
            self._update_health_text()
        if self.player.movement_ready and not self._intro_shown:
            self._intro_shown = True
            self.show_status("Starting village X=0/Z=32 · Ruined portal X=44/Z=-20", 5.0)

        if self._status_remaining > 0.0:
            self._status_remaining = max(0.0, self._status_remaining - dt)
            alpha = 245 if self._status_remaining > 0.35 else int(245 * self._status_remaining / 0.35)
            self.status_text.color = color.rgba32(255, 255, 255, alpha)
            self.modal_status_text.color = color.rgba32(255, 244, 188, alpha)
            if self._status_remaining <= 0.0:
                self.modal_status_text.enabled = False

        if self._loot_remaining > 0.0:
            self._loot_remaining = max(0.0, self._loot_remaining - dt)
            if self._loot_remaining == 0.0:
                self.hide_chest_loot()

        if not self._debug_enabled:
            return
        self._debug_elapsed += dt
        if self._debug_elapsed < DEBUG_UPDATE_INTERVAL:
            return
        self._debug_elapsed = 0.0

        fps = round(1.0 / max(float(time.dt), 1e-6))
        biome = self.world.generator.biome_name_at(math.floor(self.player.x), math.floor(self.player.z))
        mob_count = self.mob_manager.active_count if self.mob_manager is not None else 0
        clock = self.atmosphere.time_label if self.atmosphere is not None else "–"
        debug = (
            f"{PROFILE.upper()}  {fps} FPS  {clock}\n"
            f"{self.world.dimension.upper()} · XYZ {self.player.x:.1f} / {self.player.y:.1f} / {self.player.z:.1f}  {biome}\n"
            f"Chunks {self.world.visible_chunk_count}/{self.world.loaded_chunk_count}  "
            f"LOD {self.world.lod_chunk_count}  Mobs {mob_count}\n"
            f"Triangles {self.world.visible_triangle_count:,}\n"
            f"Queues G:{self.world.generation_queue_length} M:{self.world.mesh_queue_length}"
        )
        if debug != self._last_debug_text:
            self.debug_text.text = debug
            self._last_debug_text = debug
