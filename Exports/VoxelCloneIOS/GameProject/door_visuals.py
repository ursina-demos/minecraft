"""Standalone animated visuals for two-cell wooden doors.

Door rules and persistence deliberately live outside this module.  Callers pass
an authoritative :class:`world_objects.DoorAnimationState`; this controller
only creates the temporary/rendered panel hierarchy and advances its openness.
It never plays sounds or changes voxels, which keeps those side effects in the
interaction and world layers that own them.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Final, Iterable

from ursina import Entity, Texture, destroy as destroy_entity, scene, time

from block_types import (
    OAK_DOOR,
    OAK_DOOR_OPEN,
    OAK_DOOR_TOP,
    OAK_DOOR_TOP_OPEN,
)
from chunk import world_to_chunk
from render_shaders import create_texture_cutout_shader
from world_objects import (
    DoorAnimationState,
    DoorPair,
    advance_door_animation,
    horizontal_facing_vector,
)


PROJECT_ROOT: Final[Path] = Path(__file__).resolve().parent
DEFAULT_DOOR_LOWER_TEXTURE_PATH: Final[Path] = (
    PROJECT_ROOT / "assets" / "textures" / "blocks" / "oak_door_bottom.png"
)
DEFAULT_DOOR_UPPER_TEXTURE_PATH: Final[Path] = (
    PROJECT_ROOT / "assets" / "textures" / "blocks" / "oak_door_top.png"
)

# The two stacked timber panels share a hinge line inset by half their
# thickness. The terrain renderer uses the same depth in each resting pose.
DOOR_PANEL_THICKNESS: Final[float] = 0.14


def _position_tuple(value: Iterable[int]) -> tuple[int, int, int]:
    position = tuple(int(component) for component in value)
    if len(position) != 3:
        raise ValueError("Door position must contain exactly three coordinates")
    return position  # type: ignore[return-value]


def door_hinge_position(state: DoorAnimationState) -> tuple[float, float, float]:
    """Compute the hinge along the inner corner of the swinging panel."""

    x, y, z = state.pair.lower
    forward_x, _forward_y, forward_z = horizontal_facing_vector(state.facing)
    right_x, right_z = forward_z, -forward_x
    slab_offset = 0.5 - DOOR_PANEL_THICKNESS * 0.5
    panel_x = float(x) + 0.5 - float(forward_x) * slab_offset
    panel_z = float(z) + 0.5 - float(forward_z) * slab_offset
    hinge_side = -1.0 if state.hinge == "left" else 1.0
    hinge_offset = 0.5 - DOOR_PANEL_THICKNESS * 0.5
    return (
        panel_x + hinge_side * float(right_x) * hinge_offset,
        float(y),
        panel_z + hinge_side * float(right_z) * hinge_offset,
    )


def _load_optional_texture(source: object | None) -> object | None:
    """Load an existing filesystem texture, while accepting ready textures.

    Open-asset builds and test stubs may omit the standalone PNGs.  A missing or
    unloadable optional file therefore produces an untextured but still visible
    panel rather than disabling door rendering.
    """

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
    try:
        return Texture(str(path), filtering="nearest")
    except Exception:
        return None


def _retire_entity_tree(entity: Entity) -> None:
    """Immediately make a hierarchy inert, then request engine destruction."""

    for child in tuple(getattr(entity, "children", ())):
        _retire_entity_tree(child)
    try:
        entity.enabled = False
        entity.collider = None
        entity.model = None
    except Exception:
        pass
    parent = getattr(entity, "parent", None)
    try:
        destroy_entity(entity)
    except Exception:
        pass
    # The graphics-free runtime stub intentionally implements destroy as a
    # no-op.  Detaching after the call keeps replacement semantics observable
    # there without interfering with real Ursina's normal destruction path.
    children = getattr(parent, "children", None)
    try:
        if entity in children:
            children.remove(entity)
    except (AttributeError, TypeError, ValueError):
        pass


class DoorPanelVisual(Entity):
    """One hinge root containing independently textured lower and upper panels."""

    def __init__(
        self,
        state: DoorAnimationState,
        *,
        dimension: str,
        parent: Entity,
        lower_texture: object | None,
        upper_texture: object | None,
        shader: object,
        world_brightness: float,
    ) -> None:
        super().__init__(
            parent=parent,
            name=f"door_hinge_{'_'.join(map(str, state.pair.lower))}",
            model=None,
            collider=None,
            position=door_hinge_position(state),
            rotation=(0.0, state.panel_yaw_degrees, 0.0),
        )
        self.state = state
        self.dimension = str(dimension)
        # A right-hinged panel extends in local -X.  Its negative X scale also
        # mirrors the handle-bearing door art, matching the opposite hinge.
        panel_span = 1.0 if state.hinge == "left" else -1.0
        panel_x = panel_span * (0.5 - DOOR_PANEL_THICKNESS * 0.5)
        common = {
            "parent": self,
            "model": "cube",
            "collider": None,
            "scale": (panel_span, 1.0, DOOR_PANEL_THICKNESS),
            "double_sided": True,
            "shader": shader,
        }
        self.lower_panel = Entity(
            name="oak_door_lower_panel",
            texture=lower_texture,
            position=(panel_x, 0.5, 0.0),
            **common,
        )
        self.upper_panel = Entity(
            name="oak_door_upper_panel",
            texture=upper_texture,
            position=(panel_x, 1.5, 0.0),
            **common,
        )
        for panel in (self.lower_panel, self.upper_panel):
            panel.set_shader_input("mob_brightness", float(world_brightness))
            try:
                panel.set_transparency(True)
            except Exception:
                pass

    def set_world_brightness(self, value: float) -> None:
        """Match the exact terrain day/dimension multiplier during handoff."""

        brightness = max(0.18, min(1.15, float(value)))
        for panel in (self.lower_panel, self.upper_panel):
            panel.set_shader_input("mob_brightness", brightness)

    def apply_state(self, state: DoorAnimationState) -> None:
        if state.pair.lower != self.state.pair.lower:
            raise ValueError("A door visual cannot be moved to a different lower cell")
        if state.facing != self.state.facing or state.hinge != self.state.hinge:
            raise ValueError("Replace the visual when door facing or hinge changes")
        self.state = state
        self.rotation_y = state.panel_yaw_degrees


class DoorVisualController(Entity):
    """Own short-lived door transitions for the active world dimension.

    Settled doors are rendered exactly once by the chunk mesh.  ``set_state``
    creates a separate hinged panel only while openness is moving, then retires
    it as soon as it reaches the target.  State remains cached without geometry
    so a later reverse animation starts at the correct endpoint.

    The interaction layer atomically switches the two block IDs before starting
    this visual transition.  Consequently collision takes the target state at
    the start of a swing: opening clears immediately, while closing becomes
    solid immediately (the conservative point that prevents a player entering
    a closing door).

    When ``world`` is supplied, every update also checks the current dimension,
    loaded chunk, exact lower/upper IDs and saved facing.  This makes a transient
    panel disappear after portal travel, chunk unload, explosion, mining, or any
    direct mutation even when that mutation did not call :meth:`remove`.
    """

    def __init__(
        self,
        *,
        parent: Entity | None = None,
        lower_texture_path: object | None = DEFAULT_DOOR_LOWER_TEXTURE_PATH,
        upper_texture_path: object | None = DEFAULT_DOOR_UPPER_TEXTURE_PATH,
        world: object | None = None,
        dimension_provider: Callable[[], str] | None = None,
    ) -> None:
        super().__init__(
            parent=scene if parent is None else parent,
            name="door_visual_controller",
            model=None,
            collider=None,
        )
        self.lower_texture = _load_optional_texture(lower_texture_path)
        self.upper_texture = _load_optional_texture(upper_texture_path)
        # The atlas shader needs a chunk face-map and cannot render standalone
        # door textures.  This existing cutout path applies the same inherited
        # scene fog/light colour while accepting the terrain brightness scalar.
        self.panel_shader = create_texture_cutout_shader()
        self.world = world
        self._dimension_provider = dimension_provider
        self._active_dimension = self._read_dimension()
        self._states: dict[
            tuple[str, int, int, int], DoorAnimationState
        ] = {}
        self._visuals: dict[
            tuple[str, int, int, int], DoorPanelVisual
        ] = {}
        self._masked_keys: set[tuple[str, int, int, int]] = set()
        self._destroyed = False

    def _read_world_brightness(self) -> float:
        try:
            value = float(getattr(self.world, "world_brightness", 1.0))
        except (TypeError, ValueError):
            value = 1.0
        return max(0.18, min(1.15, value))

    def _read_dimension(self) -> str:
        if self._dimension_provider is not None:
            try:
                return str(self._dimension_provider())
            except Exception:
                pass
        return str(getattr(self.world, "dimension", "overworld"))

    def _synchronize_dimension(self) -> str:
        dimension = self._read_dimension()
        if dimension != self._active_dimension:
            self.clear()
            self._active_dimension = dimension
        return dimension

    @staticmethod
    def _key(
        dimension: str,
        lower: Iterable[int] | DoorPair | DoorAnimationState,
    ) -> tuple[str, int, int, int]:
        x, y, z = DoorVisualController._lower_key(lower)
        return str(dimension), x, y, z

    def _world_has_state(self, state: DoorAnimationState, dimension: str) -> bool:
        """Return whether ``state`` still represents one loaded door pair."""

        world = self.world
        if world is None:
            return True
        if str(getattr(world, "dimension", dimension)) != str(dimension):
            return False
        chunks = getattr(world, "chunks", None)
        if isinstance(chunks, dict):
            if world_to_chunk(state.pair.lower[0], state.pair.lower[2]) not in chunks:
                return False
        get_block = getattr(world, "get_block", None)
        if callable(get_block):
            expected = (
                (OAK_DOOR_OPEN, OAK_DOOR_TOP_OPEN)
                if state.open
                else (OAK_DOOR, OAK_DOOR_TOP)
            )
            if tuple(int(get_block(*cell)) for cell in state.pair.cells) != expected:
                return False
        get_rotation = getattr(world, "get_rotation", None)
        if callable(get_rotation):
            if any(
                (int(get_rotation(*cell)) & 3) != state.facing
                for cell in state.pair.cells
            ):
                return False
        return True

    def _retire_visual(
        self,
        key: tuple[str, int, int, int],
    ) -> bool:
        visual = self._visuals.pop(key, None)
        if visual is None:
            return False
        _retire_entity_tree(visual)
        return True

    def _begin_world_mask(
        self,
        key: tuple[str, int, int, int],
        state: DoorAnimationState,
    ) -> None:
        begin = getattr(self.world, "begin_door_transition", None)
        if callable(begin):
            begin(
                state.pair.lower,
                state.pair.upper,
                dimension=key[0],
            )
        self._masked_keys.add(key)

    def _end_world_mask(self, key: tuple[str, int, int, int]) -> bool:
        if key not in self._masked_keys:
            return False
        self._masked_keys.discard(key)
        end = getattr(self.world, "end_door_transition", None)
        if callable(end):
            end((key[1], key[2], key[3]), dimension=key[0])
        return True

    def _target_mesh_ready(
        self,
        key: tuple[str, int, int, int],
    ) -> bool:
        ready = getattr(self.world, "door_transition_mesh_ready", None)
        if not callable(ready):
            return True
        return bool(ready((key[1], key[2], key[3]), dimension=key[0]))

    @property
    def active_count(self) -> int:
        self._synchronize_dimension()
        return len(self._visuals)

    @property
    def active_visuals(self) -> tuple[DoorPanelVisual, ...]:
        self._synchronize_dimension()
        return tuple(self._visuals.values())

    def visual_for(
        self,
        lower: Iterable[int] | DoorPair | DoorAnimationState,
        *,
        dimension: str | None = None,
    ) -> DoorPanelVisual | None:
        current = self._synchronize_dimension()
        selected = current if dimension is None else str(dimension)
        return self._visuals.get(self._key(selected, lower))

    def state_for(
        self,
        lower: Iterable[int] | DoorPair | DoorAnimationState,
        *,
        dimension: str | None = None,
    ) -> DoorAnimationState | None:
        current = self._synchronize_dimension()
        selected = current if dimension is None else str(dimension)
        key = self._key(selected, lower)
        state = self._states.get(key)
        if state is not None and not self._world_has_state(state, selected):
            self.remove(lower, dimension=selected)
            return None
        return state

    @staticmethod
    def _lower_key(
        value: Iterable[int] | DoorPair | DoorAnimationState,
    ) -> tuple[int, int, int]:
        if isinstance(value, DoorAnimationState):
            return value.pair.lower
        if isinstance(value, DoorPair):
            return value.lower
        return _position_tuple(value)

    def set_state(
        self,
        state: DoorAnimationState,
        *,
        dimension: str | None = None,
    ) -> DoorPanelVisual | None:
        """Cache ``state`` and render it only while its panel is moving."""

        if self._destroyed:
            raise RuntimeError("Cannot add a door visual to a destroyed controller")
        if not isinstance(state, DoorAnimationState):
            raise TypeError("state must be a DoorAnimationState")
        current = self._synchronize_dimension()
        selected = current if dimension is None else str(dimension)
        if selected != current:
            raise ValueError("Door visuals can only be created in the active dimension")
        key = self._key(selected, state)
        self._retire_visual(key)
        self._states[key] = state
        if not state.animating:
            self._end_world_mask(key)
            return None
        self._begin_world_mask(key, state)
        visual = DoorPanelVisual(
            state,
            dimension=selected,
            parent=self,
            lower_texture=self.lower_texture,
            upper_texture=self.upper_texture,
            shader=self.panel_shader,
            world_brightness=self._read_world_brightness(),
        )
        self._visuals[key] = visual
        return visual

    # Interaction code can use a verb that describes the same replace/start
    # operation without coupling this renderer to input or world mutation.
    start_animation = set_state

    def remove(
        self,
        lower: Iterable[int] | DoorPair | DoorAnimationState,
        *,
        dimension: str | None = None,
    ) -> bool:
        current = self._synchronize_dimension()
        selected = current if dimension is None else str(dimension)
        key = self._key(selected, lower)
        had_state = self._states.pop(key, None) is not None
        had_visual = self._retire_visual(key)
        had_mask = self._end_world_mask(key)
        return had_visual or had_state or had_mask

    def clear(self) -> None:
        """Retire all geometry and cached state without destroying the owner."""

        for key in tuple(self._visuals):
            self._retire_visual(key)
        for key in tuple(self._masked_keys):
            self._end_world_mask(key)
        self._states.clear()

    def update(self, dt: float | None = None) -> None:
        """Advance every active visual from the authoritative state helper."""

        if self._destroyed:
            return
        delta = float(time.dt if dt is None else dt)
        dimension = self._synchronize_dimension()
        for key, state in tuple(self._states.items()):
            if key[0] != dimension or not self._world_has_state(state, key[0]):
                self.remove(state, dimension=key[0])
                continue
            visual = self._visuals.get(key)
            if visual is None:
                continue
            visual.set_world_brightness(self._read_world_brightness())
            advanced = advance_door_animation(state, delta)
            self._states[key] = advanced
            visual.apply_state(advanced)
            if not advanced.animating and self._target_mesh_ready(key):
                # The target block IDs already provide the final chunk model;
                # retire and unmask them in the same update so neither the old
                # nor new slab can overlap the moving transition panel.
                self._retire_visual(key)
                self._end_world_mask(key)

    def destroy(self) -> None:
        """Retire all panels and the controller; repeated calls are harmless."""

        if self._destroyed:
            return
        self.clear()
        self._destroyed = True
        self.enabled = False
        self.collider = None
        self.model = None
        parent = getattr(self, "parent", None)
        try:
            destroy_entity(self)
        except Exception:
            pass
        children = getattr(parent, "children", None)
        try:
            if self in children:
                children.remove(self)
        except (AttributeError, TypeError, ValueError):
            pass


__all__ = (
    "DEFAULT_DOOR_LOWER_TEXTURE_PATH",
    "DEFAULT_DOOR_UPPER_TEXTURE_PATH",
    "DOOR_PANEL_THICKNESS",
    "DoorPanelVisual",
    "DoorVisualController",
    "door_hinge_position",
)
