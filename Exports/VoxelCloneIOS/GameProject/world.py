"""Streaming world manager with bounded generation and meshing work per frame."""

from __future__ import annotations

import math
import threading
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Callable, Generator, Iterable

from panda3d.core import SamplerState
from ursina import Entity, Texture, scene, time

from block_lighting import (
    ChunkLightSnapshot,
    RUNTIME_BLOCK_LIGHT_SPECS,
    build_chunk_light_snapshot,
    select_chunk_light_sources,
    select_point_light_sources,
)
from block_types import (
    AIR,
    BED,
    BED_HEAD,
    BEDROCK,
    COBBLESTONE,
    DOOR_BLOCK_IDS,
    DRAGON_EGG,
    END_CRYSTAL,
    END_GATEWAY,
    END_PORTAL,
    FIRE,
    LAVA,
    MISSING_BLOCK,
    NETHER_PORTAL,
    OBSIDIAN,
    STONE,
    VILLAGE_WHITE_BED,
    VILLAGE_WHITE_BED_HEAD,
    VILLAGE_TORCH,
    VILLAGE_WALL_TORCH,
    VILLAGE_YELLOW_BED,
    VILLAGE_YELLOW_BED_HEAD,
    WATER,
    get_block_type,
    is_solid_block,
)
from chunk import Chunk, ChunkCoord, world_to_chunk
from chunk_renderer import ChunkRenderer
from falling_blocks import FallingBlockSimulation
from leaf_decay import LeafDecaySimulation
from chorus_support import ChorusSupportSimulation
from water_surface import (
    fluid_box_overlap_volume,
    fluid_corner_heights,
    fluid_surface_height,
)
from greedy_mesher import (
    ChunkMesh,
    DirtyFaceCell,
    affected_dirty_face_cells,
    build_chunk_mesh_job,
    build_dirty_preview_mesh,
    dirty_face_cell_index,
)
from render_shaders import create_atlas_shader, create_water_shader
from lod import build_lod_chunk
from savegame import (
    EditDict,
    FluidDepths,
    FluidSources,
    SaveFormatError,
    load_edits,
    load_fluid_state,
    save_edits,
    save_fluid_state,
)
from settings import (
    ATLAS_PATH,
    AUTOSAVE_INTERVAL,
    CHUNK_HEIGHT,
    CHUNK_SIZE_X,
    CHUNK_SIZE_Z,
    DATA_BORDER,
    DIRTY_PREVIEW_ENABLED,
    EDIT_MESH_TIME_BUDGET,
    GENERATE_BEDROCK,
    GENERATION_TIME_BUDGET,
    MAX_GENERATION_STEPS_PER_FRAME,
    MAX_MESH_STEPS_PER_FRAME,
    LOD_DOWNSAMPLE,
    LOD_ENABLED,
    LOD_START_DISTANCE,
    MAX_MESH_UPLOAD_STEPS_PER_FRAME,
    MESH_TIME_BUDGET,
    MISSING_CHUNKS_ARE_SOLID_FOR_COLLISION,
    PORTAL_CONTACT_SECONDS,
    PORTAL_COOLDOWN_SECONDS,
    RENDER_DISTANCE,
    RENDER_DISTANCE_OPTIONS,
    SAND_LEVEL,
    SAVE_PATH,
    UNLOAD_DISTANCE,
    WORLD_SEED,
)
from end import EndGenerator
from end_progress import (
    crystal_key, empty_end_progress, load_end_progress, save_end_progress,
)
from nether import NetherGenerator
from terrain import TerrainGenerator
from world_objects import (
    BlockLightSource,
    block_light_source,
    horizontal_facing_vector,
)
from world_fire import WorldFireSimulation

if TYPE_CHECKING:
    from player_controller import VoxelPlayer

_CARDINAL_NEIGHBORS: tuple[ChunkCoord, ...] = ((-1, 0), (1, 0), (0, -1), (0, 1))
_CHUNK_STRIDE_X = CHUNK_HEIGHT * CHUNK_SIZE_Z
# Minecraft updates water every five game ticks, Overworld lava every thirty,
# and Nether lava every ten.  The renderer does not store full BlockState
# fluid levels, but preserving those clocks keeps bucket-cast portals and
# last-second water placement feeling consistent with the installed client.
_FLUID_TICK_SECONDS = {
    "overworld": {WATER: 5.0 / 20.0, LAVA: 30.0 / 20.0},
    "nether": {WATER: 5.0 / 20.0, LAVA: 10.0 / 20.0},
    "end": {WATER: 5.0 / 20.0, LAVA: 30.0 / 20.0},
}
_FLUID_STEPS_PER_TICK = 24
# A falling column should form in one fluid update instead of taking one
# scheduled update per vertical block.  Keep the extra work globally bounded,
# though, so several high sources cannot monopolize a frame.
_FLUID_VERTICAL_MUTATIONS_PER_TICK = CHUNK_HEIGHT * 2
_FLUID_MAX_LEVEL = 7
_WATER_SUPPORT_NODES_PER_TICK = 384
_WATER_WASHABLE_BLOCKS = frozenset((VILLAGE_TORCH, VILLAGE_WALL_TORCH))

GenerationJob = Generator[None, None, Chunk]
MeshJob = Generator[None, None, ChunkMesh]
MeshUploadJob = Generator[None, None, None]
DoorTransitionKey = tuple[str, int, int, int]
RespawnResolvedCallback = Callable[
    [bool | None, tuple[float, float, float]], None
]
_BED_COUNTERPARTS = {
    BED: BED_HEAD,
    BED_HEAD: BED,
    VILLAGE_WHITE_BED: VILLAGE_WHITE_BED_HEAD,
    VILLAGE_WHITE_BED_HEAD: VILLAGE_WHITE_BED,
    VILLAGE_YELLOW_BED: VILLAGE_YELLOW_BED_HEAD,
    VILLAGE_YELLOW_BED_HEAD: VILLAGE_YELLOW_BED,
}
_BED_FOOT_IDS = frozenset((BED, VILLAGE_WHITE_BED, VILLAGE_YELLOW_BED))


@dataclass(slots=True)
class _PendingPlayerRespawn:
    """One streamed respawn, validated only inside its owning dimension."""

    dimension: str
    stream_position: tuple[float, float, float]
    bed_position: tuple[float, float, float] | None
    on_resolved: RespawnResolvedCallback | None = None
    emergency_probe_started: bool = False


@dataclass(slots=True)
class _WaterSupportSearch:
    """A resumable reverse flow search, bounded by the water tick budget."""

    cell: tuple[int, int, int]
    revision: int
    frontier: deque[tuple[tuple[int, int, int], int]] = field(default_factory=deque)
    distances: dict[tuple[int, int, int], int] = field(default_factory=dict)
    deferred: bool = False


@dataclass(slots=True)
class _WaterDrainState:
    queue: deque[tuple[int, int, int]] = field(default_factory=deque)
    queued: set[tuple[int, int, int]] = field(default_factory=set)
    verified: set[tuple[int, int, int]] = field(default_factory=set)
    search: _WaterSupportSearch | None = None
    revision: int = 0


class VoxelWorld(Entity):
    """Own compact chunk data, stream it, and manage chunk-level render meshes."""

    def __init__(
        self, save_path: Path = SAVE_PATH, *,
        overworld_spawn: tuple[float, float, float] | None = None,
    ) -> None:
        super().__init__(name="voxel_world_manager", model=None, collider=None)
        self._overworld_spawn = overworld_spawn
        overworld_path = Path(save_path)
        nether_path = overworld_path.with_name("nether_edits.vxe")
        end_path = overworld_path.with_name("end_edits.vxe")
        self.end_progress_path = overworld_path.with_name("end_progress.vxp")
        self.end_progress = self._load_end_progress_safely(self.end_progress_path)
        self._end_progress_dirty = False
        self._end_return_provider = None
        self._end_return_handler = None
        overworld_fluid_path = overworld_path.with_name(
            f"{overworld_path.stem.removesuffix('_edits')}_fluids.vxf"
        )
        nether_fluid_path = nether_path.with_name("nether_fluids.vxf")
        overworld_edits = self._load_save_safely(overworld_path)
        nether_edits = self._load_save_safely(nether_path)
        end_edits = self._load_save_safely(end_path)
        self._dimension_states: dict[str, dict[str, object]] = {
            "overworld": {
                "generator": TerrainGenerator(WORLD_SEED),
                "save_path": overworld_path,
                "fluid_path": overworld_fluid_path,
                "modifications": overworld_edits,
                "by_chunk": self._index_modifications(overworld_edits),
            },
            "nether": {
                "generator": NetherGenerator(),
                "save_path": nether_path,
                "fluid_path": nether_fluid_path,
                "modifications": nether_edits,
                "by_chunk": self._index_modifications(nether_edits),
            },
        }
        self._dimension_states["end"] = {
            "generator": EndGenerator(WORLD_SEED),
            "save_path": end_path,
            "fluid_path": end_path.with_name("end_fluids.vxf"),
            "modifications": end_edits,
            "by_chunk": self._index_modifications(end_edits),
        }
        self.dimension = "overworld"
        self.dimension_revision = 0
        self.generator = self._dimension_states["overworld"]["generator"]
        self.save_path = overworld_path
        self.fluid_path = overworld_fluid_path
        self.modifications = overworld_edits
        self._modifications_by_chunk = self._dimension_states["overworld"]["by_chunk"]
        self._portal_contact_elapsed = 0.0
        self._portal_cooldown = 0.0
        self._last_overworld_return: tuple[float, float, float] | None = None
        self._pending_player_respawn: _PendingPlayerRespawn | None = None
        self._fluid_elapsed: dict[str, dict[int, float]] = {
            name: {WATER: 0.0, LAVA: 0.0} for name in self._dimension_states
        }
        self._fluid_queues: dict[
            str, deque[tuple[int, int, int, int, int]]
        ] = {name: deque() for name in self._dimension_states}
        self._fluid_best_depth: dict[
            str, dict[tuple[int, int, int, int], int]
        ] = {name: {} for name in self._dimension_states}
        self._fluid_sources: dict[
            str, set[tuple[int, int, int, int]]
        ] = {name: set() for name in self._dimension_states}
        self._fluid_rebuild_pending: dict[str, set[int]] = {
            name: set() for name in self._dimension_states
        }
        self._fluid_update_active = False
        self._fluid_rebuild_active = False
        self._water_drain_states = {
            name: _WaterDrainState() for name in self._dimension_states
        }
        self._water_drain_active = False
        for name, state in self._dimension_states.items():
            sources, depths = self._load_fluid_state_safely(state["fluid_path"])
            valid_depths = {
                key: max(0, min(_FLUID_MAX_LEVEL, int(depth)))
                for key, depth in depths.items()
                if key[3] in (WATER, LAVA) and 0 <= key[1] < CHUNK_HEIGHT
            }
            valid_sources = {
                key
                for key in sources
                if key in valid_depths and key[3] in (WATER, LAVA)
            }
            self._fluid_best_depth[name].update(valid_depths)
            self._fluid_sources[name].update(valid_sources)
            self._fluid_queues[name].extend(
                self._restored_fluid_queue_entries(valid_depths)
            )
            # The existing source/depth save already describes an interrupted
            # drain. Find only its exposed heads; later ticks move the frontier
            # downstream, so loading never clears the whole remaining stream.
            drain = self._water_drain_states[name]
            for cell in self._restored_water_drain_heads(valid_depths, valid_sources):
                drain.queue.append(cell)
                drain.queued.add(cell)

        self.chunks: dict[ChunkCoord, Chunk] = {}
        self.renderers: dict[ChunkCoord, ChunkRenderer] = {}
        self.player: VoxelPlayer | None = None

        self._generation_queue: deque[ChunkCoord] = deque()
        self._generation_queued: set[ChunkCoord] = set()
        self._active_generation_coord: ChunkCoord | None = None
        self._active_generation: GenerationJob | None = None

        self._mesh_queued: set[ChunkCoord] = set()
        self._mesh_request_order: dict[ChunkCoord, int] = {}
        self._mesh_request_counter = 0
        self._urgent_mesh: set[ChunkCoord] = set()
        self._active_mesh_coord: ChunkCoord | None = None
        self._active_mesh: MeshJob | None = None
        self._active_mesh_signature: tuple[int, ...] | None = None
        self._active_mesh_chunk: Chunk | None = None
        self._active_upload_coord: ChunkCoord | None = None
        self._active_upload: MeshUploadJob | None = None
        self._active_upload_signature: tuple[int, ...] | None = None
        self._active_upload_chunk: Chunk | None = None
        self._dirty_preview_faces: dict[ChunkCoord, set[DirtyFaceCell]] = {}
        # Door transitions reuse the exact dirty-preview material mask, but
        # live independently of ordinary edits so a full remesh cannot expose
        # the target slab underneath the still-moving hinged panel.
        self._door_transition_faces: dict[
            ChunkCoord, dict[DoorTransitionKey, set[DirtyFaceCell]]
        ] = {}

        self._desired_data: set[ChunkCoord] = set()
        self._desired_render: set[ChunkCoord] = set()
        self._desired_lod: dict[ChunkCoord, int] = {}
        self._lod_cache: dict[ChunkCoord, tuple[Chunk, int, Chunk]] = {}
        self._focus_coord: ChunkCoord | None = None
        self._world_revision = 0
        self._save_dirty = False
        self._autosave_elapsed = 0.0
        self._autosave_thread: threading.Thread | None = None
        self._autosave_error: BaseException | None = None
        self._last_saved_revision = 0
        self._world_brightness = 1.0
        # Emitter discovery is derived from compact chunk bytes and keyed by
        # each chunk revision.  This avoids a full 3-D world scan for every
        # mesh upload while keeping placed/removed torches immediately live.
        self._chunk_light_source_cache: dict[
            ChunkCoord, tuple[int, tuple[BlockLightSource, ...]]
        ] = {}
        # Ambient lava audio needs exact X/Z columns and vertical ranges.  It
        # deliberately does not reuse the renderer's 4x4x4 representative
        # bins, which may discard the nearest source inside a light bin.
        self._chunk_lava_audio_cache: dict[
            ChunkCoord,
            tuple[int, tuple[tuple[int, int, int, int], ...]],
        ] = {}
        # Lava can create several emitters during one fluid tick.  Neighboring
        # renderer snapshots are coalesced here and refreshed once per frame.
        self._pending_block_light_refresh: set[ChunkCoord] = set()
        self._fire_simulation = WorldFireSimulation(self)
        self._falling_simulation = FallingBlockSimulation(self)
        self._leaf_decay_simulation = LeafDecaySimulation(self)
        self._chorus_support_simulation = ChorusSupportSimulation(self)
        self._block_change_callback = None
        self.render_distance = int(RENDER_DISTANCE)
        self._unload_margin = max(1, int(UNLOAD_DISTANCE) - int(RENDER_DISTANCE))
        self.unload_distance = self.render_distance + self._unload_margin

        if not ATLAS_PATH.is_file():
            raise FileNotFoundError(f"Missing block atlas: {ATLAS_PATH}")
        self.atlas_texture = Texture(str(ATLAS_PATH), filtering="nearest")
        try:
            self.atlas_texture.repeat = False
            panda_texture = getattr(self.atlas_texture, "_texture", None)
            if panda_texture is not None:
                panda_texture.set_minfilter(SamplerState.FT_nearest)
                panda_texture.set_magfilter(SamplerState.FT_nearest)
                panda_texture.set_anisotropic_degree(1)
        except Exception:
            pass
        self.opaque_shader = create_atlas_shader()
        self.water_shader = create_water_shader()
        self._water_animation_time = 0.0
        scene.set_shader_input("water_time", self._water_animation_time)

        self._restore_end_progress_edits()
        self._refresh_streaming((0, 0))

    @staticmethod
    def _load_save_safely(path: Path) -> EditDict:
        try:
            return load_edits(path)
        except (OSError, SaveFormatError) as exc:
            corrupt_path = path.with_suffix(path.suffix + ".corrupt")
            try:
                if path.exists():
                    path.replace(corrupt_path)
            except OSError:
                pass
            print(f"Ignoring invalid voxel save file: {exc}")
            return {}

    @staticmethod
    def _load_fluid_state_safely(
        path: Path,
    ) -> tuple[FluidSources, FluidDepths]:
        try:
            return load_fluid_state(path)
        except (OSError, SaveFormatError, ValueError) as exc:
            corrupt_path = path.with_suffix(path.suffix + ".corrupt")
            try:
                if path.exists():
                    path.replace(corrupt_path)
            except OSError:
                pass
            print(f"Ignoring invalid voxel fluid-state file: {exc}")
            return set(), {}

    @staticmethod
    def _restored_fluid_queue_entries(
        depths: FluidDepths,
    ) -> tuple[tuple[int, int, int, int, int], ...]:
        """Resume only the terminal cell of each saved vertical flow run.

        VXFL1 persists every visible flowing cell.  Requeuing the complete
        column used to make every height spread sideways after a reload,
        turning one waterfall into a stack of horizontal sheets.  A run's
        bottom cell is sufficient: the update loop can continue falling from
        it and deliberately spreads only at that terminal height.
        """

        return tuple(
            (*key, depth)
            for key, depth in sorted(depths.items())
            if (key[0], key[1] - 1, key[2], key[3]) not in depths
        )

    @staticmethod
    def _restored_water_drain_heads(depths: FluidDepths, sources: FluidSources):
        for (x, y, z, fluid), depth in sorted(depths.items(), key=lambda item: (-item[0][1], item[1], item[0])):
            if fluid != WATER or (x, y, z, fluid) in sources:
                continue
            above = depths.get((x, y + 1, z, WATER))
            if above is not None and above <= depth:
                continue
            if any(depths.get((x + dx, y, z + dz, WATER), 8) < depth
                   for dx, dz in _CARDINAL_NEIGHBORS):
                continue
            yield (x, y, z)

    @staticmethod
    def _index_modifications(edits: EditDict) -> defaultdict[ChunkCoord, EditDict]:
        indexed: defaultdict[ChunkCoord, EditDict] = defaultdict(dict)
        for key, value in edits.items():
            indexed[world_to_chunk(key[0], key[2])][key] = value
        return indexed

    @property
    def world_revision(self) -> int:
        return self._world_revision

    def set_player(self, player: VoxelPlayer) -> None:
        self.player = player
        focus = world_to_chunk(player.x, player.z)
        self._refresh_streaming(focus)

    def update(self) -> None:
        self._water_animation_time = (
            self._water_animation_time + min(max(float(time.dt), 0.0), 0.25)
        ) % 4096.0
        scene.set_shader_input("water_time", self._water_animation_time)
        if self.player is not None:
            focus = world_to_chunk(self.player.x, self.player.z)
            if focus != self._focus_coord:
                self._refresh_streaming(focus)
            if (
                getattr(self, "_pending_player_respawn", None) is None
                and self._update_portal_transition()
            ):
                return

        self._update_fluids()
        if (
            getattr(self, "_pending_player_respawn", None) is None
            and (self.player is None or getattr(self.player, "movement_ready", True))
        ):
            self._get_fire_simulation().update(float(time.dt))
            self._get_falling_simulation().update(float(time.dt))
            self._get_leaf_decay_simulation().update(float(time.dt))
            self._get_chorus_support_simulation().update(float(time.dt))

        # A real Panda/GPU upload is explicitly one bounded stage per frame and
        # gets the frame to itself.  This prevents generation + meshing + upload
        # budgets from stacking into a visible hitch.
        if self._active_upload is not None:
            self._process_mesh_upload()
        # Player edits get a short, larger CPU-mesh budget and temporarily take
        # precedence over background terrain generation.
        elif self._urgent_mesh:
            self._process_mesh_budget()
        else:
            self._process_generation_budget()
            self._process_mesh_budget()

        self._advance_pending_player_respawn()
        self._flush_block_light_refreshes()

        self._poll_autosave()
        self._autosave_elapsed += min(max(float(time.dt), 0.0), 0.25)
        if self._save_dirty and self._autosave_elapsed >= AUTOSAVE_INTERVAL:
            self._start_autosave()

    # ------------------------------------------------------------------
    # Dimensions and portals
    # ------------------------------------------------------------------
    @staticmethod
    def _load_end_progress_safely(path: Path) -> dict[str, object]:
        try:
            return load_end_progress(path)
        except (OSError, SaveFormatError, ValueError) as exc:
            try:
                if path.exists():
                    path.replace(path.with_suffix(path.suffix + ".corrupt"))
            except OSError:
                pass
            print(f"Ignoring invalid End progression file: {exc}")
            return empty_end_progress()

    def _set_end_progress_block(self, position: tuple[int, int, int], block_id: int) -> None:
        """Replay an encounter-owned edit in either loaded or inactive End data."""
        x, y, z = map(int, position)
        if not 0 <= y < CHUNK_HEIGHT:
            return
        state = self._dimension_states["end"]
        coord = world_to_chunk(x, z)
        if self.dimension == "end" and coord in self.chunks:
            self.set_block(x, y, z, block_id)
            return
        value = (int(block_id), 0)
        if state["modifications"].get((x, y, z)) == value:
            return
        state["modifications"][(x, y, z)] = value
        state["by_chunk"].setdefault(coord, {})[(x, y, z)] = value
        if self.dimension == "end":
            self._world_revision += 1
            self._save_dirty = True
            if getattr(self, "_active_generation_coord", None) == coord:
                self._cancel_active_generation(requeue=True)
        else:
            state["dirty"] = True

    def _restore_end_progress_edits(self) -> None:
        """Make separate atomic terrain/progression saves converge after a crash."""
        for key in self.end_progress.get("destroyed_crystals", []):
            position = tuple(int(part) for part in crystal_key(key).split(","))
            self._set_end_progress_block(position, AIR)
        if not self.end_progress.get("dragon_defeated", False):
            return
        generator = self._dimension_states["end"]["generator"]
        x, y, z = map(int, generator.exit_portal_center)
        for dx in range(-1, 2):
            for dz in range(-1, 2):
                self._set_end_progress_block((x + dx, y, z + dz), END_PORTAL)
        self._set_end_progress_block((x, y + 1, z), BEDROCK)
        egg_position = (x, y + 2, z)
        # A removed egg leaves an explicit AIR edit. Honor that record forever,
        # while a crash before the initial terrain write can recreate its reward.
        if egg_position not in self._dimension_states["end"]["modifications"]:
            self._set_end_progress_block(egg_position, DRAGON_EGG)
        for plan in generator.gateway_plans():
            self._set_end_progress_block(tuple(map(int, plan.position)), END_GATEWAY)

    def is_end_crystal_destroyed(self, position: tuple[int, int, int] | str) -> bool:
        return crystal_key(position) in self.end_progress.get("destroyed_crystals", [])

    def is_end_shulker_defeated(self, position: tuple[int, int, int] | str) -> bool:
        from end_city_save_compat import legacy_end_shulker_defeated

        generator = getattr(self, "_dimension_states", {}).get("end", {}).get("generator")
        return legacy_end_shulker_defeated(
            generator, position, self.end_progress.get("defeated_shulkers", []),
        )

    def _mark_end_position_progress(self, field: str, position: tuple[int, int, int] | str) -> bool:
        key = crystal_key(position)
        records = self.end_progress.setdefault(field, [])
        if key in records:
            return False
        records.append(key)
        records.sort()
        self._end_progress_dirty = True
        self._world_revision += 1
        self._save_dirty = True
        return True

    def mark_end_crystal_destroyed(self, position: tuple[int, int, int] | str) -> bool:
        changed = self._mark_end_position_progress("destroyed_crystals", position)
        if changed:
            voxel = tuple(int(part) for part in crystal_key(position).split(","))
            self._set_end_progress_block(voxel, AIR)
        return changed

    def mark_end_shulker_defeated(self, position: tuple[int, int, int] | str) -> bool:
        return self._mark_end_position_progress("defeated_shulkers", position)

    def mark_end_dragon_defeated(self) -> bool:
        if self.end_progress.get("dragon_defeated", False):
            return False
        self.end_progress["dragon_defeated"] = True
        self._end_progress_dirty = True
        self._world_revision += 1
        self._save_dirty = True
        self._restore_end_progress_edits()
        return True

    def set_end_return_provider(self, provider: Callable[[], object] | None) -> None:
        self._end_return_provider = provider if callable(provider) else None

    def mark_end_credits_seen(self) -> bool:
        """Record the first completed victory return, dirtying progress exactly once."""
        if not self.end_progress.get("dragon_defeated", False) or self.end_progress.get("credits_seen", False):
            return False
        self.end_progress["credits_seen"] = True
        self._end_progress_dirty = True
        self._world_revision += 1
        self._save_dirty = True
        return True

    def set_end_return_handler(
        self, handler: Callable[[Callable[[], bool]], bool] | None,
    ) -> None:
        """Intercept the first victory exit; return True to defer to the continuation.

        The zero-argument continuation performs the normal Overworld respawn at
        most once. A declining or absent handler keeps normal portal behavior.
        The handler owns presentation and marks credits seen after a successful
        continuation; merely entering the portal does not consume the first view.
        """
        self._end_return_handler = handler if callable(handler) else None

    def _return_from_end(self) -> bool:
        boss = getattr(getattr(self, "mob_manager", None), "end_boss", None)
        if bool(getattr(boss, "death_animation_active", False)):
            # A fatal hit above the fountain must show the complete spectacle
            # before standing in its newly unlocked portal opens the credits.
            return False
        point = self._end_return_provider() if callable(self._end_return_provider) else None
        bed = None
        if getattr(point, "dimension", None) == "overworld":
            bed = (float(point.x), float(point.y), float(point.z))
        returned = False
        result = False

        def return_to_overworld() -> bool:
            nonlocal returned, result
            if not returned:
                returned = True
                result = self.begin_player_respawn("overworld", bed_position=bed)
            return result

        handler = getattr(self, "_end_return_handler", None)
        if (self.end_progress.get("dragon_defeated", False)
                and not self.end_progress.get("credits_seen", False)
                and callable(handler)
                and handler(return_to_overworld)):
            return True
        return return_to_overworld()

    def _prepare_end_arrival_platform(
        self, destination: tuple[float, float, float], *, radius: int = 2,
    ) -> None:
        """Rebuild the small arrival platform and headroom before streaming it."""
        x, y, z = (math.floor(float(value)) for value in destination)
        floor_y = y - 1
        for dx in range(-radius, radius + 1):
            for dz in range(-radius, radius + 1):
                self._set_end_progress_block((x + dx, floor_y, z + dz), OBSIDIAN)
                for dy in range(3):
                    self._set_end_progress_block((x + dx, y + dy, z + dz), AIR)

    def _travel_end_gateway(self) -> bool:
        if self.player is None:
            return False
        return self.travel_end_gateway_from(tuple(map(float, self.player.position)))

    def travel_end_gateway_from(self, position: tuple[float, float, float]) -> bool:
        """Transport a player or their pearl through an active generated gateway."""
        if self.dimension != "end" or self.player is None:
            return False
        if not self.end_progress.get("dragon_defeated", False):
            return False
        if self._portal_cooldown > 0.0:
            return False
        plans = tuple(self.generator.gateway_plans())
        if not plans:
            return False
        plan = min(plans, key=lambda candidate: sum(
            (float(candidate.position[axis]) - float(position[axis])) ** 2
            for axis in range(3)
        ))
        if sum((float(plan.position[axis]) - float(position[axis])) ** 2
               for axis in range(3)) > 16.0:
            return False
        destination = tuple(map(float, plan.destination))
        self.save_now()
        self._clear_streaming_runtime()
        self.dimension_revision += 1
        self._prepare_end_arrival_platform(destination, radius=1)
        # A destination platform can overlap a gateway's surrounding air.
        self._restore_end_progress_edits()
        self._portal_contact_elapsed = 0.0
        self._portal_cooldown = PORTAL_COOLDOWN_SECONDS
        self._stream_player_to(destination)
        return True

    def _player_end_portal_kind(self) -> int:
        if self.player is None or not self.player.movement_ready:
            return AIR
        x, z = math.floor(self.player.x), math.floor(self.player.z)
        feet = math.floor(self.player.y)
        for offset in (0, 1, 2, -1):
            block_id = self.get_block(x, feet + offset, z)
            if block_id in (END_PORTAL, END_GATEWAY):
                return block_id
        return AIR

    def _player_is_in_portal(self) -> bool:
        if self.player is None or not self.player.movement_ready:
            return False
        x = math.floor(self.player.x)
        z = math.floor(self.player.z)
        feet = math.floor(self.player.y)
        return any(
            self.get_block(x, feet + offset, z) == NETHER_PORTAL
            for offset in (0, 1, 2)
        )

    def _update_portal_transition(self) -> bool:
        dt = min(max(float(time.dt), 0.0), 0.25)
        self._portal_cooldown = max(0.0, self._portal_cooldown - dt)
        end_kind = self._player_end_portal_kind()
        if self._portal_cooldown > 0.0 or not (end_kind or self._player_is_in_portal()):
            self._portal_contact_elapsed = 0.0
            return False
        self._portal_contact_elapsed += dt
        if self._portal_contact_elapsed < PORTAL_CONTACT_SECONDS:
            return False
        if end_kind == END_GATEWAY:
            return self._travel_end_gateway()
        if end_kind == END_PORTAL:
            if self.dimension == "overworld":
                return self.switch_dimension("end")
            if self.dimension == "end":
                return self._return_from_end()
            return False
        if self.dimension not in {"overworld", "nether"}:
            return False
        target = "nether" if self.dimension == "overworld" else "overworld"
        return self.switch_dimension(target)

    def _position_outside_current_portal(self) -> tuple[float, float, float]:
        """Return a nearby point clear of the active portal plane.

        Ruined portals can face either horizontal axis.  Remembering a point
        perpendicular to the plane avoids returning inside an obsidian side
        column or immediately retriggering the portal.
        """

        assert self.player is not None
        x = math.floor(self.player.x)
        z = math.floor(self.player.z)
        feet = math.floor(self.player.y)

        def portal_at(wx: int, wz: int) -> bool:
            return any(
                self.get_block(wx, feet + offset, wz) == NETHER_PORTAL
                for offset in (0, 1, 2)
            )

        spans_x = portal_at(x - 1, z) or portal_at(x + 1, z)
        spans_z = portal_at(x, z - 1) or portal_at(x, z + 1)
        player_x = float(self.player.x)
        player_y = float(self.player.y)
        player_z = float(self.player.z)

        # Try both portal faces before nearby tangent/vertical alternatives.
        # This point is captured while the Overworld chunks are still loaded,
        # so edits such as a wall beside the frame are part of the decision.
        if spans_z and not spans_x:
            faces = ((3.0, 0.0), (-3.0, 0.0))
            tangent = (0.0, 1.0)
        else:
            faces = ((0.0, 3.0), (0.0, -3.0))
            tangent = (1.0, 0.0)
        for vertical in (0.0, 1.0, 2.0, 3.0, -1.0, -2.0):
            for along in (0.0, 1.0, -1.0, 2.0, -2.0):
                for face_x, face_z in faces:
                    candidate = (
                        player_x + face_x + tangent[0] * along,
                        player_y + vertical,
                        player_z + face_z + tangent[1] * along,
                    )
                    if self._arrival_position_is_safe(candidate):
                        return candidate

        # A heavily enclosed portal can defeat the immediate face probes. Find
        # the nearest top surface in the already streamed neighborhood instead
        # of ever saving a point inside a solid block.
        offsets = sorted(
            (
                (dx, dz)
                for dx in range(-8, 9)
                for dz in range(-8, 9)
            ),
            key=lambda value: (
                max(abs(value[0]), abs(value[1])),
                abs(value[0]) + abs(value[1]),
                value,
            ),
        )
        body_layers = max(2, math.ceil(float(getattr(self.player, "height", 1.8))))
        for dx, dz in offsets:
            candidate_x = math.floor(player_x) + dx + 0.5
            candidate_z = math.floor(player_z) + dz + 0.5
            for floor_y in range(CHUNK_HEIGHT - body_layers - 1, -1, -1):
                candidate = (candidate_x, floor_y + 1.0001, candidate_z)
                if self._arrival_position_is_safe(candidate):
                    return candidate

        # The active portal interior is non-solid and the transition cooldown
        # prevents an immediate bounce; retain it only for a pathological world
        # with no collision-safe cell in the 17×17 search area.
        return player_x, player_y, player_z

    def _arrival_position_is_safe(
        self,
        position: tuple[float, float, float],
    ) -> bool:
        """Check a player's complete body and supporting floor at an arrival."""

        if self.player is None:
            return False
        center_x, feet_y, center_z = map(float, position)
        width = max(0.1, float(getattr(self.player, "width", 0.62)))
        height = max(0.1, float(getattr(self.player, "height", 1.80)))
        half_width = width * 0.5
        epsilon = 1e-5
        min_x = math.floor(center_x - half_width + epsilon)
        max_x = math.floor(center_x + half_width - epsilon)
        min_z = math.floor(center_z - half_width + epsilon)
        max_z = math.floor(center_z + half_width - epsilon)
        min_y = math.floor(feet_y + epsilon)
        max_y = math.floor(feet_y + height - epsilon)
        # Spawn/portal feet use a 0.0001 lift above the block top; step far
        # enough below that lift to inspect the supporting voxel, not the air
        # cell occupied by the player's feet.
        floor_y = math.floor(feet_y - 1e-3)
        if floor_y < 0 or max_y >= CHUNK_HEIGHT:
            return False

        for block_x in range(min_x, max_x + 1):
            for block_z in range(min_z, max_z + 1):
                if not self.is_solid(block_x, floor_y, block_z):
                    return False
                for block_y in range(min_y, max_y + 1):
                    block_id = self.get_block(block_x, block_y, block_z)
                    if is_solid_block(block_id) or block_id in (LAVA, NETHER_PORTAL):
                        return False
        return True

    def _clear_streaming_runtime(self) -> None:
        self._flush_falling_blocks()
        self._cancel_active_upload(requeue=False)
        self._cancel_active_mesh(requeue=False)
        self._cancel_active_generation(requeue=False)
        for renderer in tuple(self.renderers.values()):
            renderer.destroy()
        self.chunks.clear()
        self.renderers.clear()
        self._generation_queue.clear()
        self._generation_queued.clear()
        self._mesh_queued.clear()
        self._mesh_request_order.clear()
        self._urgent_mesh.clear()
        self._dirty_preview_faces.clear()
        self._door_transition_faces.clear()
        self._desired_data.clear()
        self._desired_render.clear()
        self._desired_lod.clear()
        self._lod_cache.clear()
        self._chunk_light_source_cache.clear()
        self._chunk_lava_audio_cache.clear()
        self._pending_block_light_refresh.clear()
        self._focus_coord = None
        fire = getattr(self, "_fire_simulation", None)
        if fire is not None:
            fire.reset()
        falling = getattr(self, "_falling_simulation", None)
        if falling is not None:
            falling.reset()
        leaves = getattr(self, "_leaf_decay_simulation", None)
        if leaves is not None:
            leaves.reset()
        chorus = getattr(self, "_chorus_support_simulation", None)
        if chorus is not None:
            chorus.reset()

    def portal_destination_position(
        self,
        target: str,
    ) -> tuple[float, float, float]:
        """Return the collision-safe arrival anchor beside a target portal."""

        target_name = str(target).strip().lower()
        if target_name not in self._dimension_states:
            raise ValueError(f"Unknown dimension: {target!r}")
        if target_name == "nether":
            generator = self._dimension_states["nether"]["generator"]
            spawn = getattr(generator, "spawn_position", None)
            if callable(spawn):
                return tuple(map(float, spawn()))
        if target_name == "overworld" and self._last_overworld_return is not None:
            return tuple(map(float, self._last_overworld_return))
        return self.dimension_spawn_position(target_name)

    def dimension_spawn_position(
        self,
        target: str,
    ) -> tuple[float, float, float]:
        """Return a dimension's own world spawn, independent of portal history."""

        target_name = str(target).strip().lower()
        if target_name not in self._dimension_states:
            raise ValueError(f"Unknown dimension: {target!r}")
        if target_name == "overworld" and self._overworld_spawn is not None:
            return self._overworld_spawn
        generator = self._dimension_states[target_name]["generator"]
        spawn = getattr(generator, "spawn_position", None)
        if target_name in {"nether", "end"} and callable(spawn):
            return tuple(map(float, spawn()))
        surface = max(int(generator.surface_height(0, 0)), SAND_LEVEL)
        return 0.5, float(surface) + 1.0001, 0.5

    def switch_dimension(
        self,
        target: str,
        *,
        destination: tuple[float, float, float] | None = None,
        portal_travel: bool = True,
        prepare_end_platform: bool = True,
    ) -> bool:
        """Atomically swap generator/save data and stream the destination."""

        target_name = str(target).strip().lower()
        if target_name not in self._dimension_states or target_name == self.dimension:
            return False
        if self.player is None:
            return False

        # Flush the dimension being left, then replace all streamed data.
        self.save_now()
        if target_name == "end" and prepare_end_platform:
            self._prepare_end_arrival_platform(
                self.dimension_spawn_position("end") if destination is None else destination
            )
        if portal_travel:
            self._pending_player_respawn = None
        if portal_travel and self.dimension == "overworld" and target_name == "nether":
            self._last_overworld_return = self._position_outside_current_portal()
        mob_manager = getattr(self, "mob_manager", None)
        queue_portal_contacts = getattr(
            mob_manager,
            "queue_current_portal_contacts",
            None,
        )
        if portal_travel and {self.dimension, target_name} == {"overworld", "nether"} and callable(queue_portal_contacts):
            queue_portal_contacts(target_name)
        self._clear_streaming_runtime()

        state = self._dimension_states[target_name]
        self.dimension = target_name
        self.dimension_revision += 1
        self.generator = state["generator"]
        self.save_path = state["save_path"]
        self.fluid_path = state["fluid_path"]
        self.modifications = state["modifications"]
        self._modifications_by_chunk = state["by_chunk"]
        target_dirty = bool(state.pop("dirty", False))
        self._world_revision = int(target_dirty)
        self._last_saved_revision = 0
        self._save_dirty = target_dirty
        self._autosave_elapsed = 0.0
        self._portal_contact_elapsed = 0.0
        self._portal_cooldown = PORTAL_COOLDOWN_SECONDS

        target_position = (
            self.portal_destination_position(target_name)
            if destination is None
            else tuple(map(float, destination))
        )
        self._stream_player_to(target_position)
        return True

    def _stream_player_to(self, position: tuple[float, float, float]) -> None:
        """Park the player at a target while its collision neighborhood loads."""

        if self.player is None:
            return
        target_position = tuple(map(float, position))
        self.player.position = target_position
        self.player.vertical_velocity = 0.0
        self.player.grounded = False
        if hasattr(self.player, "fall_distance"):
            self.player.fall_distance = 0.0
        if hasattr(self.player, "_fall_cushioned"):
            self.player._fall_cushioned = False
        self.player.movement_ready = False
        self._refresh_streaming(world_to_chunk(target_position[0], target_position[2]))

    def restore_player_session(self, session: object) -> bool:
        """Resume exact coordinates without portal terrain or spawn searches."""
        from player_session import normalize_player_session

        saved = normalize_player_session(session)
        if saved is None or self.player is None:
            return False
        self._pending_player_respawn = None
        if saved.dimension != self.dimension:
            if not self.switch_dimension(
                saved.dimension, destination=saved.position,
                portal_travel=False, prepare_end_platform=False,
            ):
                return False
        else:
            self._stream_player_to(saved.position)
        self._last_overworld_return = saved.overworld_return
        # A saved position may be inside a portal. Allow the restored scene
        # to become playable before a fresh portal contact can travel again.
        self._portal_contact_elapsed = 0.0
        self._portal_cooldown = PORTAL_COOLDOWN_SECONDS
        return True

    @staticmethod
    def _canonical_bed_respawn_position(
        position: tuple[float, float, float],
    ) -> tuple[float, float, float]:
        """Centre a persisted bed-cell anchor on its voxel column."""

        x, y, z = (float(component) for component in position)
        if not all(math.isfinite(component) for component in (x, y, z)):
            raise ValueError("Respawn coordinates must be finite")
        return math.floor(x) + 0.5, y, math.floor(z) + 0.5

    def begin_player_respawn(
        self,
        target: str,
        *,
        bed_position: tuple[float, float, float] | None = None,
        on_resolved: RespawnResolvedCallback | None = None,
    ) -> bool:
        """Stream and validate a bed respawn without reading an unloaded world.

        A death transition deliberately reuses the normal dimension swap but
        disables portal bookkeeping: dying must neither move portal-contact
        mobs nor overwrite the player's remembered Overworld portal return.
        """

        if self.player is None:
            return False
        target_name = str(target).strip().lower()
        if target_name not in self._dimension_states:
            target_name = self.dimension
            bed_position = None
        canonical_bed: tuple[float, float, float] | None = None
        if bed_position is not None:
            try:
                canonical_bed = self._canonical_bed_respawn_position(bed_position)
            except (TypeError, ValueError, OverflowError):
                canonical_bed = None
        stream_position = canonical_bed or self.dimension_spawn_position(target_name)
        pending = _PendingPlayerRespawn(
            target_name,
            stream_position,
            canonical_bed,
            on_resolved if callable(on_resolved) else None,
        )
        self._pending_player_respawn = pending
        if target_name != self.dimension:
            if not self.switch_dimension(
                target_name,
                destination=stream_position,
                portal_travel=False,
            ):
                self._pending_player_respawn = None
                return False
        else:
            self._stream_player_to(stream_position)
        self._advance_pending_player_respawn()
        return True

    def _complete_bed_exists_below(
        self,
        position: tuple[float, float, float],
    ) -> bool:
        """Validate matching head/foot IDs and rotation for a saved bed cell."""

        x = math.floor(position[0])
        y = math.floor(position[1]) - 1
        z = math.floor(position[2])
        if not 0 <= y < CHUNK_HEIGHT:
            return False
        block_id = self.get_block(x, y, z)
        counterpart_id = _BED_COUNTERPARTS.get(block_id)
        if counterpart_id is None:
            return False
        facing = int(self.get_rotation(x, y, z)) & 3
        dx, _dy, dz = horizontal_facing_vector(facing)
        if block_id in _BED_FOOT_IDS:
            counterpart = (x + dx, y, z + dz)
        else:
            counterpart = (x - dx, y, z - dz)
        return (
            self.get_block(*counterpart) == counterpart_id
            and (int(self.get_rotation(*counterpart)) & 3) == facing
        )

    def _advance_pending_player_respawn(self) -> bool:
        """Finish a pending respawn once its target collision data is ready."""

        pending = getattr(self, "_pending_player_respawn", None)
        if pending is None or self.player is None:
            return False
        if pending.dimension != self.dimension:
            self._pending_player_respawn = None
            return False
        target = pending.stream_position
        if not self.is_ready_for_player(target[0], target[2]):
            return False

        if pending.bed_position is not None:
            bed = pending.bed_position
            if (
                self._complete_bed_exists_below(bed)
                and self._arrival_position_is_safe(bed)
            ):
                self._finish_player_respawn(pending, bed, used_bed=True)
                return True

            # The owning dimension is now authoritative: only at this point
            # may a missing/blocked bed be rejected and replaced by its world
            # spawn.  Re-focus streaming if that spawn lies in another chunk.
            pending.bed_position = None
            pending.stream_position = self.dimension_spawn_position(self.dimension)
            self._stream_player_to(pending.stream_position)
            return False

        safe_position = self._find_safe_respawn_near(target)
        if safe_position is None:
            if not pending.emergency_probe_started:
                # A finite save can obstruct the normal spawn neighborhood.
                # Stream one deterministic chunk beyond the complete edited
                # extent, where the generator's normal surface invariants are
                # authoritative, then perform exactly one final bounded scan.
                pending.emergency_probe_started = True
                pending.stream_position = self._unmodified_respawn_probe_position()
                self._stream_player_to(pending.stream_position)
                return False
            # A shipped generator should always provide a supported, clear
            # cell in the clean probe neighborhood.  Treat violation of that
            # invariant as a terminal frozen state rather than clipping the
            # player or repeating the scan forever.
            self._fail_player_respawn(pending)
            return False
        if not self.is_ready_for_player(safe_position[0], safe_position[2]):
            pending.stream_position = safe_position
            self._stream_player_to(safe_position)
            return False
        self._finish_player_respawn(pending, safe_position, used_bed=False)
        return True

    def _find_safe_respawn_near(
        self,
        preferred: tuple[float, float, float],
    ) -> tuple[float, float, float] | None:
        """Find the nearest collision-safe surface around a dimension spawn."""

        preferred_position = tuple(map(float, preferred))
        if self._arrival_position_is_safe(preferred_position):
            return preferred_position
        origin_x = math.floor(preferred_position[0])
        origin_z = math.floor(preferred_position[2])
        offsets = sorted(
            ((dx, dz) for dx in range(-8, 9) for dz in range(-8, 9)),
            key=lambda value: (
                max(abs(value[0]), abs(value[1])),
                abs(value[0]) + abs(value[1]),
                value,
            ),
        )
        body_layers = max(2, math.ceil(float(getattr(self.player, "height", 1.8))))
        maximum_floor = max(0, CHUNK_HEIGHT - body_layers - 1)
        preferred_floor = max(
            0,
            min(maximum_floor, math.floor(preferred_position[1]) - 1),
        )
        # Scan outward from the preferred Nether/Overworld spawn height rather
        # than taking only each column's highest surface.  The latter sees the
        # Nether bedrock roof first and can miss the guaranteed portal platform
        # below it.  Both horizontal and vertical searches are strictly bounded.
        floor_levels = sorted(
            range(maximum_floor + 1),
            key=lambda y: (abs(y - preferred_floor), y),
        )
        # Prefer dry ground, but allow a water spawn as the final safe option.
        for allow_water in (False, True):
            for dx, dz in offsets:
                x = origin_x + dx + 0.5
                z = origin_z + dz + 0.5
                for floor_y in floor_levels:
                    candidate = (x, float(floor_y) + 1.0001, z)
                    if (
                        not allow_water
                        and self.get_block(x, floor_y + 1, z) == WATER
                    ):
                        continue
                    if self._arrival_position_is_safe(candidate):
                        return candidate
        return None

    def _unmodified_respawn_probe_position(self) -> tuple[float, float, float]:
        """Return a deterministic chunk centre beyond all persisted edits."""

        occupied: list[ChunkCoord] = []
        by_chunk = getattr(self, "_modifications_by_chunk", {})
        items = getattr(by_chunk, "items", None)
        if callable(items):
            occupied = [
                (int(coord[0]), int(coord[1]))
                for coord, edits in items()
                if edits
            ]
        extent = max(
            (max(abs(chunk_x), abs(chunk_z)) for chunk_x, chunk_z in occupied),
            default=0,
        )
        probe_chunk_x = extent + DATA_BORDER + 3
        probe_x = probe_chunk_x * CHUNK_SIZE_X + CHUNK_SIZE_X * 0.5
        probe_z = CHUNK_SIZE_Z * 0.5
        spawn_y = self.dimension_spawn_position(self.dimension)[1]
        return float(probe_x), float(spawn_y), float(probe_z)

    def _fail_player_respawn(self, pending: _PendingPlayerRespawn) -> None:
        """End an impossible fallback without enabling unsafe movement."""

        if self.player is None or self._pending_player_respawn is not pending:
            return
        target_position = tuple(map(float, self.player.position))
        self._pending_player_respawn = None
        self.player.movement_ready = False
        callback = pending.on_resolved
        if callback is not None:
            callback(None, target_position)

    def _finish_player_respawn(
        self,
        pending: _PendingPlayerRespawn,
        position: tuple[float, float, float],
        *,
        used_bed: bool,
    ) -> None:
        """Commit a resolved position and release player movement atomically."""

        if self.player is None or self._pending_player_respawn is not pending:
            return
        target_position = tuple(map(float, position))
        self._pending_player_respawn = None
        self.player.position = target_position
        self.player.vertical_velocity = 0.0
        self.player.grounded = False
        if hasattr(self.player, "fall_distance"):
            self.player.fall_distance = 0.0
        if hasattr(self.player, "_fall_cushioned"):
            self.player._fall_cushioned = False
        self.player.movement_ready = self.is_ready_for_player(
            target_position[0], target_position[2]
        )
        callback = pending.on_resolved
        if callback is not None:
            callback(bool(used_bed), target_position)

    # ------------------------------------------------------------------
    # Streaming
    # ------------------------------------------------------------------
    def set_render_distance(self, distance: int) -> int:
        """Change the live chunk radius and immediately reprioritize streaming."""

        supported = tuple(sorted({max(1, int(value)) for value in RENDER_DISTANCE_OPTIONS}))
        requested = int(distance)
        if requested not in supported:
            requested = min(supported, key=lambda value: (abs(value - requested), value))
        if requested == self.render_distance:
            return self.render_distance
        self.render_distance = requested
        self.unload_distance = requested + self._unload_margin
        if self.player is not None:
            self._refresh_streaming(world_to_chunk(self.player.x, self.player.z))
        try:
            from ursina import camera

            camera.clip_plane_far = float(
                (self.unload_distance + DATA_BORDER + 2) * CHUNK_SIZE_X
            )
        except (AttributeError, ImportError):
            pass
        return self.render_distance

    def cycle_render_distance(self) -> int:
        """Cycle the safe in-game choices exposed by the F6 UI control."""

        supported = tuple(sorted({max(1, int(value)) for value in RENDER_DISTANCE_OPTIONS}))
        next_distance = next(
            (value for value in supported if value > self.render_distance),
            supported[0],
        )
        return self.set_render_distance(next_distance)

    def _refresh_streaming(self, focus: ChunkCoord) -> None:
        self._focus_coord = focus
        focus_x, focus_z = focus
        data_radius = self.render_distance + DATA_BORDER

        desired_data: list[ChunkCoord] = []
        desired_render: set[ChunkCoord] = set()
        desired_lod: dict[ChunkCoord, int] = {}
        for dz in range(-data_radius, data_radius + 1):
            for dx in range(-data_radius, data_radius + 1):
                coord = (focus_x + dx, focus_z + dz)
                desired_data.append(coord)
                distance = max(abs(dx), abs(dz))
                if distance <= self.render_distance:
                    desired_render.add(coord)
                    desired_lod[coord] = int(
                        LOD_ENABLED and distance >= LOD_START_DISTANCE
                    )
        desired_data.sort(
            key=lambda coord: (
                max(abs(coord[0] - focus_x), abs(coord[1] - focus_z)),
                (coord[0] - focus_x) ** 2 + (coord[1] - focus_z) ** 2,
            )
        )

        previous_render = self._desired_render
        previous_lod = self._desired_lod
        self._desired_data = set(desired_data)
        self._desired_render = desired_render
        self._desired_lod = desired_lod
        lod_changed = {
            coord
            for coord, level in desired_lod.items()
            if coord not in previous_render or previous_lod.get(coord) != level
        }
        # A chunk outside the render set reverts to full-resolution sampling.
        # Its still-visible neighbours must replace any coarse water corners.
        lod_changed.update(
            coord for coord, level in previous_lod.items()
            if coord not in desired_lod and level != 0
        )
        # A chunk border is meshed using both chunks' render representations.
        # Water corners also sample diagonal chunks. Rebuild every touching
        # neighbour when either render representation changes.
        lod_affected = set(lod_changed)
        for coord in tuple(lod_changed):
            lod_affected.update(self._neighbor_coords(coord))
        for coord in lod_affected:
            chunk = self.chunks.get(coord)
            if chunk is None:
                continue
            chunk.dirty = True
            self._lod_cache.pop(coord, None)

        # Drop stale queued work immediately when the player enters a new chunk.
        # This avoids generating old terrain while the visible area is waiting.
        if (
            self._active_generation_coord is not None
            and self._active_generation_coord not in self._desired_data
        ):
            self._cancel_active_generation(requeue=False)
        if (
            self._active_mesh_coord is not None
            and self._active_mesh_coord not in self._desired_render
        ):
            self._cancel_active_mesh(requeue=False)
        if (
            self._active_upload_coord is not None
            and self._active_upload_coord not in self._desired_render
        ):
            self._cancel_active_upload(requeue=False)

        self._urgent_mesh.intersection_update(desired_render)
        for coord in tuple(self._mesh_queued):
            if coord not in desired_render:
                self._discard_queued_mesh(coord)
        self._generation_queue.clear()
        self._generation_queued.clear()
        for coord in desired_data:
            chunk = self.chunks.get(coord)
            if chunk is None:
                self._queue_generation(coord)
                continue
            chunk.render_requested = coord in desired_render
            renderer = self.renderers.get(coord)
            if renderer is not None:
                renderer.set_visible(chunk.render_requested)
            if chunk.render_requested and chunk.dirty and self._can_mesh(coord):
                self._request_mesh(coord)

        for coord, chunk in self.chunks.items():
            if coord not in desired_render:
                chunk.render_requested = False
                renderer = self.renderers.get(coord)
                if renderer is not None:
                    renderer.set_visible(False)

        self._reprioritize_active_work_after_focus()
        self._unload_far_chunks(focus)

    def _focus_distance_key(self, coord: ChunkCoord) -> tuple[int, int]:
        if self._focus_coord is None:
            return 0, 0
        dx = coord[0] - self._focus_coord[0]
        dz = coord[1] - self._focus_coord[1]
        return max(abs(dx), abs(dz)), dx * dx + dz * dz

    def _reprioritize_active_work_after_focus(self) -> None:
        """Preempt only when the new focus has genuinely better pending work."""

        if self._active_generation_coord is not None and self._generation_queue:
            next_coord = self._generation_queue[0]
            active_coord = self._active_generation_coord
            if self._focus_distance_key(next_coord) < self._focus_distance_key(
                active_coord
            ):
                self._cancel_active_generation(requeue=True)
                self._generation_queue = deque(
                    sorted(self._generation_queue, key=self._focus_distance_key)
                )

        if not self._mesh_queued:
            return
        next_mesh = min(self._mesh_queued, key=self._mesh_sort_key)
        next_key = self._mesh_sort_key(next_mesh)[:3]
        if self._active_mesh_coord is not None:
            active_key = self._mesh_sort_key(self._active_mesh_coord)[:3]
            if next_key < active_key:
                self._cancel_active_mesh(requeue=True)
        elif self._active_upload_coord is not None:
            active_key = self._mesh_sort_key(self._active_upload_coord)[:3]
            if next_key < active_key:
                self._cancel_active_upload(requeue=True)

    def _cancel_active_generation(self, *, requeue: bool) -> None:
        coord = self._active_generation_coord
        job = self._active_generation
        self._active_generation = None
        self._active_generation_coord = None
        if job is not None:
            try:
                job.close()
            except Exception:
                pass
        if requeue and coord is not None:
            self._queue_generation(coord)

    def _queue_generation(self, coord: ChunkCoord) -> None:
        if coord in self.chunks or coord in self._generation_queued:
            return
        if coord == self._active_generation_coord:
            return
        self._generation_queue.append(coord)
        self._generation_queued.add(coord)

    def _process_generation_budget(self) -> None:
        deadline = perf_counter() + GENERATION_TIME_BUDGET
        steps = 0
        while steps < MAX_GENERATION_STEPS_PER_FRAME:
            if steps > 0 and perf_counter() >= deadline:
                break

            if self._active_generation is None:
                coord = self._next_generation_coord()
                if coord is None:
                    break
                edits = self._modifications_by_chunk.get(coord)
                self._active_generation_coord = coord
                self._active_generation = self.generator.generate_chunk_job(
                    coord[0], coord[1], edits
                )

            assert self._active_generation is not None
            try:
                next(self._active_generation)
                steps += 1
            except StopIteration as finished:
                chunk = finished.value
                self._active_generation = None
                self._active_generation_coord = None
                self._finish_generated_chunk(chunk)
                steps += 1

    def _next_generation_coord(self) -> ChunkCoord | None:
        while self._generation_queue:
            coord = self._generation_queue.popleft()
            self._generation_queued.discard(coord)
            if coord in self.chunks:
                continue
            if coord not in self._desired_data:
                continue
            return coord
        return None

    def _finish_generated_chunk(self, chunk: Chunk) -> None:
        coord = chunk.coord
        if self._focus_coord is not None:
            distance = max(
                abs(coord[0] - self._focus_coord[0]),
                abs(coord[1] - self._focus_coord[1]),
            )
            if distance > self.unload_distance:
                return

        chunk.render_requested = coord in self._desired_render
        self.chunks[coord] = chunk
        self._chunk_light_source_cache.pop(coord, None)
        getattr(self, "_end_object_visual_cache", {}).pop(coord, None)
        self._refresh_block_lights_near((coord,), defer=True)

        # A newly available border can change both chunks' visible faces.
        affected = (coord, *self._neighbor_coords(coord))
        for affected_coord in affected:
            affected_chunk = self.chunks.get(affected_coord)
            if affected_chunk is None:
                continue
            affected_chunk.dirty = True
            affected_chunk.revision += 1
            if affected_chunk.render_requested and self._can_mesh(affected_coord):
                self._request_mesh(affected_coord)

    def _unload_far_chunks(self, focus: ChunkCoord) -> None:
        focus_x, focus_z = focus
        to_unload = [
            coord
            for coord in self.chunks
            if max(abs(coord[0] - focus_x), abs(coord[1] - focus_z)) > self.unload_distance
        ]
        self._flush_falling_blocks(to_unload)
        for coord in to_unload:
            if coord == self._active_upload_coord:
                self._cancel_active_upload(requeue=False)
            if coord == self._active_mesh_coord:
                self._cancel_active_mesh(requeue=False)
            chunk = self.chunks.pop(coord, None)
            if chunk is None:
                continue
            renderer = self.renderers.pop(coord, None)
            if renderer is not None:
                renderer.destroy()
            self._discard_queued_mesh(coord)
            self._urgent_mesh.discard(coord)
            self._generation_queued.discard(coord)
            self._dirty_preview_faces.pop(coord, None)
            self._door_transition_faces.pop(coord, None)
            self._lod_cache.pop(coord, None)
            self._chunk_light_source_cache.pop(coord, None)
            self._refresh_block_lights_near((coord,), defer=True)
            if coord == self._active_generation_coord:
                self._cancel_active_generation(requeue=False)

    # ------------------------------------------------------------------
    # Time-sliced greedy meshing
    # ------------------------------------------------------------------
    def _enqueue_mesh_coord(self, coord: ChunkCoord) -> None:
        if coord in self._mesh_queued:
            return
        self._mesh_request_counter += 1
        self._mesh_request_order[coord] = self._mesh_request_counter
        self._mesh_queued.add(coord)

    def _discard_queued_mesh(self, coord: ChunkCoord) -> None:
        self._mesh_queued.discard(coord)
        self._mesh_request_order.pop(coord, None)

    def _request_mesh(self, coord: ChunkCoord, *, priority: bool = False) -> None:
        chunk = self.chunks.get(coord)
        if chunk is None or not chunk.render_requested or not self._can_mesh(coord):
            return
        if priority:
            if coord not in self._urgent_mesh:
                self._urgent_mesh.add(coord)
                # Preserve FIFO as the final tie-breaker among equally near edits.
                self._discard_queued_mesh(coord)

        if coord == self._active_mesh_coord:
            if priority:
                self._cancel_active_mesh(requeue=False)
            else:
                return
        elif (
            priority
            and self._active_mesh_coord is not None
            and self._active_mesh_coord not in self._urgent_mesh
        ):
            # An edit should not wait behind a partially built streaming chunk.
            self._cancel_active_mesh(requeue=True)

        if coord == self._active_upload_coord:
            if priority:
                self._cancel_active_upload(requeue=False)
            else:
                return
        elif (
            priority
            and self._active_upload_coord is not None
            and self._active_upload_coord not in self._urgent_mesh
        ):
            self._cancel_active_upload(requeue=True)

        self._enqueue_mesh_coord(coord)

    def _cancel_active_mesh(self, *, requeue: bool) -> None:
        coord = self._active_mesh_coord
        job = self._active_mesh
        self._active_mesh = None
        self._active_mesh_coord = None
        self._active_mesh_signature = None
        self._active_mesh_chunk = None
        if job is not None:
            try:
                job.close()
            except Exception:
                pass
        if requeue and coord is not None:
            chunk = self.chunks.get(coord)
            if (
                chunk is not None
                and chunk.render_requested
                and chunk.dirty
                and self._can_mesh(coord)
            ):
                self._enqueue_mesh_coord(coord)

    def _cancel_active_upload(self, *, requeue: bool) -> None:
        coord = self._active_upload_coord
        job = self._active_upload
        renderer = self.renderers.get(coord) if coord is not None else None
        if renderer is not None:
            renderer.cancel_staged_replace()
        self._active_upload = None
        self._active_upload_coord = None
        self._active_upload_signature = None
        self._active_upload_chunk = None
        if job is not None:
            try:
                job.close()
            except Exception:
                pass
        if requeue and coord is not None:
            chunk = self.chunks.get(coord)
            if (
                chunk is not None
                and chunk.render_requested
                and chunk.dirty
                and self._can_mesh(coord)
            ):
                self._enqueue_mesh_coord(coord)

    def _mesh_sort_key(self, coord: ChunkCoord) -> tuple[int, int, int, int]:
        chunk = self.chunks[coord]
        priority_class = 0 if coord in self._urgent_mesh else (1 if not chunk.mesh_built else 2)
        if self._focus_coord is None:
            chebyshev = squared = 0
        else:
            dx = coord[0] - self._focus_coord[0]
            dz = coord[1] - self._focus_coord[1]
            chebyshev = max(abs(dx), abs(dz))
            squared = dx * dx + dz * dz
        return (
            priority_class,
            chebyshev,
            squared,
            self._mesh_request_order.get(coord, 0),
        )

    def _process_mesh_budget(self) -> None:
        if self._active_upload is not None:
            return

        if self._active_mesh_coord is not None and (
            self.chunks.get(self._active_mesh_coord) is not self._active_mesh_chunk
            or self._mesh_signature(self._active_mesh_coord)
            != self._active_mesh_signature
        ):
            self._cancel_active_mesh(requeue=True)

        budget = EDIT_MESH_TIME_BUDGET if self._urgent_mesh else MESH_TIME_BUDGET
        deadline = perf_counter() + budget
        steps = 0
        while steps < MAX_MESH_STEPS_PER_FRAME:
            if steps > 0 and perf_counter() >= deadline:
                break

            if self._active_mesh is None:
                coord = self._next_mesh_coord()
                if coord is None:
                    break
                chunk = self.chunks[coord]
                self._active_mesh_coord = coord
                self._active_mesh_signature = self._mesh_signature(coord)
                self._active_mesh_chunk = chunk
                render_chunk = self._render_chunk_for(coord)
                self._active_mesh = build_chunk_mesh_job(
                    render_chunk,
                    self._make_meshing_neighbor_getter(coord),
                    self.fluid_height_at,
                )

            assert self._active_mesh_coord is not None
            assert self._active_mesh is not None

            try:
                next(self._active_mesh)
                steps += 1
            except StopIteration as finished:
                coord = self._active_mesh_coord
                signature = self._active_mesh_signature
                built_chunk = self._active_mesh_chunk
                self._active_mesh = None
                self._active_mesh_coord = None
                self._active_mesh_signature = None
                self._active_mesh_chunk = None
                if (
                    coord is not None
                    and self.chunks.get(coord) is built_chunk
                    and self._mesh_signature(coord) == signature
                ):
                    self._start_mesh_upload(
                        coord,
                        finished.value,
                        signature,
                        built_chunk,
                    )
                elif coord is not None:
                    self._enqueue_mesh_coord(coord)
                # Backpressure: never hold more than this one completed CPU mesh.
                break

    def _next_mesh_coord(self) -> ChunkCoord | None:
        while self._mesh_queued:
            invalid: list[ChunkCoord] = []
            for coord in self._mesh_queued:
                chunk = self.chunks.get(coord)
                if (
                    chunk is None
                    or not chunk.render_requested
                    or (not chunk.dirty and chunk.mesh_built)
                    or not self._can_mesh(coord)
                ):
                    invalid.append(coord)
            for coord in invalid:
                self._discard_queued_mesh(coord)
                self._urgent_mesh.discard(coord)
            if not self._mesh_queued:
                break

            coord = min(self._mesh_queued, key=self._mesh_sort_key)
            self._discard_queued_mesh(coord)
            chunk = self.chunks.get(coord)
            if chunk is not None:
                return coord
        return None

    def _mesh_signature(self, coord: ChunkCoord) -> tuple[int, ...] | None:
        chunk = self.chunks.get(coord)
        if chunk is None:
            return None
        values = [id(chunk), chunk.mesh_revision, self._desired_lod.get(coord, 0)]
        for neighbor_coord in self._neighbor_coords(coord):
            neighbor = self.chunks.get(neighbor_coord)
            values.extend(
                (0, -1, 0)
                if neighbor is None
                else (id(neighbor), neighbor.mesh_revision, self._desired_lod.get(neighbor_coord, 0))
            )
        return tuple(values)

    def _render_chunk_for(self, coord: ChunkCoord) -> Chunk:
        source = self.chunks[coord]
        if self._desired_lod.get(coord, 0) <= 0:
            return source
        cached = self._lod_cache.get(coord)
        if cached is not None and cached[0] is source and cached[1] == source.mesh_revision:
            return cached[2]
        coarse = build_lod_chunk(source, LOD_DOWNSAMPLE)
        self._lod_cache[coord] = (source, source.mesh_revision, coarse)
        return coarse

    def _make_meshing_neighbor_getter(self, coord: ChunkCoord):
        """Capture all nine chunks used by faces and shared water corners."""

        x, z = coord
        center = self._render_chunk_for(coord)
        neighbors = {
            (nx - x, nz - z): self._render_chunk_for((nx, nz))
            for nx, nz in self._neighbor_coords(coord)
            if (nx, nz) in self.chunks
        }
        origin_x = x * CHUNK_SIZE_X
        origin_z = z * CHUNK_SIZE_Z
        stride_x = CHUNK_HEIGHT * CHUNK_SIZE_Z

        def getter(world_x: int, y: int, world_z: int) -> tuple[int, int]:
            if y < 0:
                return (BEDROCK if GENERATE_BEDROCK and self.dimension != "end" else AIR), 0
            if y >= CHUNK_HEIGHT:
                return AIR, 0

            local_x = world_x - origin_x
            local_z = world_z - origin_z
            source = center
            if not (
                0 <= local_x < CHUNK_SIZE_X and 0 <= local_z < CHUNK_SIZE_Z
            ):
                source = neighbors.get(
                    (local_x // CHUNK_SIZE_X, local_z // CHUNK_SIZE_Z)
                )
                if source is None:
                    return MISSING_BLOCK, 0
                local_x %= CHUNK_SIZE_X
                local_z %= CHUNK_SIZE_Z

            index = y + CHUNK_HEIGHT * local_z + stride_x * local_x
            return source.blocks[index], source.rotations[index]

        return getter

    def _light_sources_in_chunk(
        self,
        coord: ChunkCoord,
    ) -> tuple[BlockLightSource, ...]:
        """Return cached emitters with lava work proportional to its surface."""

        chunk = self.chunks.get(coord)
        if chunk is None:
            return ()
        light_cache = getattr(self, "_chunk_light_source_cache", None)
        if light_cache is None:
            light_cache = {}
            self._chunk_light_source_cache = light_cache
        cached = light_cache.get(coord)
        if cached is not None and cached[0] == chunk.revision:
            return cached[1]

        origin_x = chunk.chunk_x * CHUNK_SIZE_X
        origin_z = chunk.chunk_z * CHUNK_SIZE_Z
        sources: list[BlockLightSource] = []
        # A deep lava ocean contains thousands of luminous voxels but the
        # renderer can consume only eight nearby emitters.  The exact audio
        # index below records contiguous vertical runs; only each run's two
        # exposed caps need compete for a representative 4x4x4 light bin.
        lava_bins: dict[
            tuple[int, int, int],
            tuple[
                tuple[int, int, int, int],
                tuple[int, int, int],
                BlockLightSource,
            ],
        ] = {}
        blocks = chunk.blocks
        # Non-lava emitters are sparse and still require exact discovery.
        # Crucially, this scan performs no world lookups for the thousands of
        # interior lava cells in a deep ocean.
        for local_x in range(CHUNK_SIZE_X):
            x_offset = local_x * _CHUNK_STRIDE_X
            for local_z in range(CHUNK_SIZE_Z):
                column_offset = x_offset + local_z * CHUNK_HEIGHT
                for y in range(chunk.column_tops[local_x * CHUNK_SIZE_Z + local_z]):
                    block_id = int(blocks[column_offset + y])
                    if block_id == LAVA or block_id not in RUNTIME_BLOCK_LIGHT_SPECS:
                        continue
                    source = block_light_source(
                        (origin_x + local_x, y, origin_z + local_z),
                        block_id,
                        RUNTIME_BLOCK_LIGHT_SPECS,
                    )
                    if source is not None:
                        sources.append(source)

        for world_x, low_y, high_y, world_z in self._lava_audio_runs_in_chunk(coord):
            local_x = world_x - origin_x
            local_z = world_z - origin_z
            column_offset = local_x * _CHUNK_STRIDE_X + local_z * CHUNK_HEIGHT
            for y in (low_y,) if low_y == high_y else (low_y, high_y):
                exposed = int(
                    y == 0 or int(blocks[column_offset + y - 1]) != LAVA
                ) + int(
                    y == CHUNK_HEIGHT - 1
                    or int(blocks[column_offset + y + 1]) != LAVA
                )
                for delta_x, delta_z in _CARDINAL_NEIGHBORS:
                    neighbor_x = local_x + delta_x
                    neighbor_z = local_z + delta_z
                    if (
                        0 <= neighbor_x < CHUNK_SIZE_X
                        and 0 <= neighbor_z < CHUNK_SIZE_Z
                    ):
                        neighbor_id = int(
                            blocks[
                                neighbor_x * _CHUNK_STRIDE_X
                                + neighbor_z * CHUNK_HEIGHT
                                + y
                            ]
                        )
                    else:
                        neighbor_id = self.get_block(
                            world_x + delta_x,
                            y,
                            world_z + delta_z,
                        )
                    exposed += int(neighbor_id != LAVA)

                world_cell = (world_x, y, world_z)
                source = block_light_source(
                    world_cell,
                    LAVA,
                    RUNTIME_BLOCK_LIGHT_SPECS,
                )
                if source is None:
                    continue
                bin_key = (
                    world_cell[0] // 4,
                    world_cell[1] // 4,
                    world_cell[2] // 4,
                )
                # Favor the most exposed cell, then a higher cap; stable world
                # coordinates settle every remaining tie deterministically.
                rank = (
                    exposed,
                    world_cell[1],
                    -world_cell[0],
                    -world_cell[2],
                )
                candidate = (rank, world_cell, source)
                previous = lava_bins.get(bin_key)
                if previous is None or candidate[0] > previous[0]:
                    lava_bins[bin_key] = candidate
        sources.extend(
            record[2] for _key, record in sorted(lava_bins.items())
        )
        snapshot = tuple(sources)
        light_cache[coord] = (chunk.revision, snapshot)
        return snapshot

    def _lava_audio_runs_in_chunk(
        self,
        coord: ChunkCoord,
    ) -> tuple[tuple[int, int, int, int], ...]:
        """Index exact lava columns as compact inclusive vertical runs."""

        chunk = self.chunks.get(coord)
        if chunk is None:
            return ()
        audio_cache = getattr(self, "_chunk_lava_audio_cache", None)
        if audio_cache is None:
            audio_cache = {}
            self._chunk_lava_audio_cache = audio_cache
        cached = audio_cache.get(coord)
        if cached is not None and cached[0] == chunk.revision:
            return cached[1]

        origin_x = chunk.chunk_x * CHUNK_SIZE_X
        origin_z = chunk.chunk_z * CHUNK_SIZE_Z
        blocks = chunk.blocks
        runs: list[tuple[int, int, int, int]] = []
        for local_x in range(CHUNK_SIZE_X):
            x_offset = local_x * _CHUNK_STRIDE_X
            for local_z in range(CHUNK_SIZE_Z):
                column_offset = x_offset + local_z * CHUNK_HEIGHT
                top = int(chunk.column_tops[local_x * CHUNK_SIZE_Z + local_z])
                y = 0
                while y < top:
                    if int(blocks[column_offset + y]) != LAVA:
                        y += 1
                        continue
                    low_y = y
                    y += 1
                    while y < top and int(blocks[column_offset + y]) == LAVA:
                        y += 1
                    runs.append(
                        (
                            origin_x + local_x,
                            low_y,
                            y - 1,
                            origin_z + local_z,
                        )
                    )
        snapshot = tuple(runs)
        audio_cache[coord] = (chunk.revision, snapshot)
        return snapshot

    def nearest_loaded_lava_position(
        self,
        observer: object,
        *,
        max_distance: float = 32.0,
    ) -> tuple[float, float, float] | None:
        """Return the nearest exact loaded lava center without chunk loads."""

        try:
            position = (
                float(getattr(observer, "x")),
                float(getattr(observer, "y")),
                float(getattr(observer, "z")),
            )
        except Exception:
            try:
                position = (
                    float(observer[0]),  # type: ignore[index]
                    float(observer[1]),  # type: ignore[index]
                    float(observer[2]),  # type: ignore[index]
                )
            except Exception:
                return None
        try:
            distance_limit = float(max_distance)
        except (TypeError, ValueError):
            return None
        if (
            not all(math.isfinite(component) for component in position)
            or not math.isfinite(distance_limit)
            or distance_limit < 0.0
        ):
            return None

        center_chunk = world_to_chunk(position[0], position[2])
        chunk_radius_x = int(math.ceil(distance_limit / CHUNK_SIZE_X))
        chunk_radius_z = int(math.ceil(distance_limit / CHUNK_SIZE_Z))
        limit_squared = distance_limit * distance_limit
        best_key: tuple[float, tuple[int, int, int]] | None = None
        best_position: tuple[float, float, float] | None = None
        for coord in sorted(tuple(self.chunks)):
            if (
                abs(coord[0] - center_chunk[0]) > chunk_radius_x
                or abs(coord[1] - center_chunk[1]) > chunk_radius_z
            ):
                continue
            for world_x, low_y, high_y, world_z in self._lava_audio_runs_in_chunk(coord):
                # Nearest voxel center in an inclusive integer run.  At an
                # exact half-way tie choose the lower cell for stable results.
                nearest_y = max(
                    low_y,
                    min(high_y, int(math.ceil(position[1] - 1.0))),
                )
                cell = (world_x, nearest_y, world_z)
                source_position = (
                    world_x + 0.5,
                    nearest_y + 0.5,
                    world_z + 0.5,
                )
                distance_squared = sum(
                    (source_position[index] - position[index]) ** 2
                    for index in range(3)
                )
                if distance_squared > limit_squared:
                    continue
                candidate_key = (distance_squared, cell)
                if best_key is None or candidate_key < best_key:
                    best_key = candidate_key
                    best_position = source_position
        return best_position

    def _block_light_snapshot(self, coord: ChunkCoord):
        """Select the eight emitters most relevant to this rendered chunk."""

        candidates: list[BlockLightSource] = []
        for delta_x in (-1, 0, 1):
            for delta_z in (-1, 0, 1):
                neighbor = (coord[0] + delta_x, coord[1] + delta_z)
                candidates.extend(self._light_sources_in_chunk(neighbor))
        sources = select_chunk_light_sources(
            candidates,
            coord[0],
            coord[1],
            max_sources=8,
        )
        return build_chunk_light_snapshot(sources, coord[0], coord[1])

    def block_light_snapshot_at(self, position: Iterable[float]) -> ChunkLightSnapshot:
        """Return up to eight nearby emitters for a moving actor's position.

        Discovery reuses the same revision-cached sparse source lists as the
        chunk renderers. With a maximum light radius of 15 and 16-block chunk
        widths, the surrounding 3x3 chunks contain every possible contributor.
        Snapshot uniforms use the queried position's chunk-local coordinates.
        """

        point = tuple(float(value) for value in position)
        if len(point) != 3 or not all(math.isfinite(value) for value in point):
            raise ValueError("position must contain three finite coordinates")
        coord = world_to_chunk(point[0], point[2])
        candidates: list[BlockLightSource] = []
        for delta_x in (-1, 0, 1):
            for delta_z in (-1, 0, 1):
                neighbor = (coord[0] + delta_x, coord[1] + delta_z)
                candidates.extend(self._light_sources_in_chunk(neighbor))
        sources = select_point_light_sources(candidates, point)
        return build_chunk_light_snapshot(sources, coord[0], coord[1])

    def _refresh_block_lights_near(
        self,
        changed: Iterable[ChunkCoord],
        *,
        defer: bool = False,
    ) -> None:
        """Invalidate and coalesce shaders in a 15-block light neighborhood."""

        pending = getattr(self, "_pending_block_light_refresh", None)
        if pending is None:
            pending = set()
            self._pending_block_light_refresh = pending
        light_cache = getattr(self, "_chunk_light_source_cache", None)
        if light_cache is None:
            light_cache = {}
            self._chunk_light_source_cache = light_cache
        audio_cache = getattr(self, "_chunk_lava_audio_cache", None)
        if audio_cache is None:
            audio_cache = {}
            self._chunk_lava_audio_cache = audio_cache
        for coord in changed:
            for delta_x in (-1, 0, 1):
                for delta_z in (-1, 0, 1):
                    neighbor = (coord[0] + delta_x, coord[1] + delta_z)
                    # Border exposure is part of a chunk's cached lava-light
                    # representatives.  Loading, unloading or editing either
                    # side must therefore invalidate both neighbors, not only
                    # the chunk whose byte array changed.
                    light_cache.pop(neighbor, None)
                    audio_cache.pop(neighbor, None)
                    pending.add(neighbor)
        if not defer:
            self._flush_block_light_refreshes()

    def _flush_block_light_refreshes(self) -> None:
        """Apply each queued chunk-light snapshot at most once this frame."""

        pending = getattr(self, "_pending_block_light_refresh", None)
        if not pending:
            return
        refresh = tuple(sorted(pending))
        pending.clear()
        for coord in refresh:
            renderer = self.renderers.get(coord)
            if renderer is not None:
                renderer.set_block_lights(self._block_light_snapshot(coord))

    def _start_mesh_upload(
        self,
        coord: ChunkCoord,
        mesh_data: ChunkMesh,
        signature: tuple[int, ...] | None,
        chunk: Chunk | None,
    ) -> None:
        if chunk is None or not chunk.render_requested:
            self._urgent_mesh.discard(coord)
            return
        renderer = self.renderers.get(coord)
        if renderer is None:
            renderer = ChunkRenderer(
                coord[0],
                coord[1],
                self.atlas_texture,
                self.opaque_shader,
                self.water_shader,
            )
            renderer.set_world_brightness(self._world_brightness)
            self.renderers[coord] = renderer
        renderer.set_block_lights(self._block_light_snapshot(coord))
        self._pending_block_light_refresh.discard(coord)
        self._active_upload_coord = coord
        self._active_upload_signature = signature
        self._active_upload_chunk = chunk
        self._active_upload = renderer.replace_job(
            mesh_data,
            progressive=not chunk.mesh_built,
        )

    def _process_mesh_upload(self) -> None:
        for _ in range(MAX_MESH_UPLOAD_STEPS_PER_FRAME):
            coord = self._active_upload_coord
            job = self._active_upload
            chunk = self._active_upload_chunk
            if coord is None or job is None or chunk is None:
                self._cancel_active_upload(requeue=False)
                return
            if (
                self.chunks.get(coord) is not chunk
                or not chunk.render_requested
                or self._mesh_signature(coord) != self._active_upload_signature
            ):
                self._cancel_active_upload(requeue=True)
                return

            try:
                next(job)
            except StopIteration:
                renderer = self.renderers.get(coord)
                self._active_upload = None
                self._active_upload_coord = None
                self._active_upload_signature = None
                self._active_upload_chunk = None
                if renderer is None or self.chunks.get(coord) is not chunk:
                    return
                renderer.set_visible(True)
                self._dirty_preview_faces.pop(coord, None)
                chunk.mesh_built = True
                chunk.dirty = False
                # replace_job intentionally clears its old preview at commit.
                # Reapply a live door transition mask before this update frame
                # can be rendered, so the new target slab never flashes behind
                # the hinged panel.
                if self._door_transition_faces.get(coord):
                    self._refresh_dirty_preview(coord)
                chunk.triangle_count = renderer.triangle_count
                self._urgent_mesh.discard(coord)
            return

    def _show_dirty_preview_for_edit(
        self,
        world_x: int,
        y: int,
        world_z: int,
    ) -> None:
        """Redraw the edit and all liquid faces sharing its changed corners."""

        self._show_dirty_preview_for_edits(((world_x, y, world_z),))

    def _show_dirty_preview_for_edits(
        self, positions: Iterable[tuple[int, int, int]]
    ) -> None:
        """Merge shared-corner overlays before updating each renderer once."""

        if not DIRTY_PREVIEW_ENABLED:
            return

        faces: dict[ChunkCoord, set[DirtyFaceCell]] = defaultdict(set)
        affected_cells: set[tuple[int, int, int]] = set()
        for world_x, y, world_z in positions:
            affected_cells.add((world_x, y, world_z))
            # A cell contributes to four shared corners in its own layer.
            # Its presence above liquid also controls the full-column height.
            for wy in (y - 1, y):
                if not 0 <= wy < CHUNK_HEIGHT:
                    continue
                for wx in range(world_x - 1, world_x + 2):
                    for wz in range(world_z - 1, world_z + 2):
                        if self.get_block(wx, wy, wz) in (WATER, LAVA):
                            affected_cells.add((wx, wy, wz))
        for cell in affected_cells:
            for coord, cells in affected_dirty_face_cells(*cell).items():
                faces[coord].update(cells)

        refresh: list[ChunkCoord] = []
        for coord, cells in faces.items():
            if self._desired_lod.get(coord, 0) > 0:
                continue
            chunk = self.chunks.get(coord)
            renderer = self.renderers.get(coord)
            # A chunk without a stable mesh does not need a preview: its first
            # greedy build already sees the current block data.
            if chunk is None or renderer is None or not chunk.mesh_built:
                continue
            tracked = self._dirty_preview_faces.setdefault(coord, set())
            tracked.update(cells)
            refresh.append(coord)

        for coord in refresh:
            self._refresh_dirty_preview(coord)

    def _refresh_dirty_preview(self, coord: ChunkCoord) -> None:
        cells = set(self._dirty_preview_faces.get(coord, ()))
        for transition_cells in self._door_transition_faces.get(coord, {}).values():
            cells.update(transition_cells)
        chunk = self.chunks.get(coord)
        renderer = self.renderers.get(coord)
        if renderer is None:
            return
        if not cells:
            renderer.clear_dirty_preview()
            if chunk is not None:
                chunk.triangle_count = renderer.triangle_count
            return
        if chunk is None or not chunk.mesh_built:
            return

        preview_mesh = build_dirty_preview_mesh(
            chunk,
            cells,
            self._make_meshing_neighbor_getter(coord),
            self.fluid_height_at,
        )
        renderer.show_dirty_preview(
            preview_mesh,
            (dirty_face_cell_index(cell) for cell in cells),
        )
        chunk.triangle_count = renderer.triangle_count

    @staticmethod
    def _door_transition_key(
        dimension: str,
        lower: Iterable[int],
    ) -> DoorTransitionKey:
        position = tuple(int(component) for component in lower)
        if len(position) != 3:
            raise ValueError(
                "Door position must contain exactly three coordinates"
            )
        return str(dimension), position[0], position[1], position[2]

    def begin_door_transition(
        self,
        lower: Iterable[int],
        upper: Iterable[int] | None = None,
        *,
        dimension: str | None = None,
    ) -> bool:
        """Mask both static door halves until animation and remesh agree.

        The existing dirty-preview builder deliberately omits custom block
        models.  Masking the six face-map cells of each door half therefore
        removes the stale/target chunk slab while still reconstructing any
        ordinary neighboring cube faces that share those material cells.
        """

        selected = self.dimension if dimension is None else str(dimension)
        if selected != self.dimension:
            return False
        key = self._door_transition_key(selected, lower)
        lower_cell = (key[1], key[2], key[3])
        if upper is None:
            upper_cell = (lower_cell[0], lower_cell[1] + 1, lower_cell[2])
        else:
            normalized_upper = tuple(int(component) for component in upper)
            if len(normalized_upper) != 3:
                raise ValueError(
                    "Door position must contain exactly three coordinates"
                )
            upper_cell = normalized_upper  # type: ignore[assignment]

        touched: set[ChunkCoord] = set()
        for cell in (lower_cell, upper_cell):
            coord = world_to_chunk(cell[0], cell[2])
            local_faces = affected_dirty_face_cells(*cell).get(coord, set())
            if not local_faces:
                continue
            transitions = self._door_transition_faces.setdefault(coord, {})
            transitions.setdefault(key, set()).update(local_faces)
            touched.add(coord)
        for coord in touched:
            self._refresh_dirty_preview(coord)
        return bool(touched)

    def door_transition_mesh_ready(
        self,
        lower: Iterable[int],
        *,
        dimension: str | None = None,
    ) -> bool:
        """Return whether the stable renderer contains the current door IDs."""

        selected = self.dimension if dimension is None else str(dimension)
        if selected != self.dimension:
            return False
        key = self._door_transition_key(selected, lower)
        coord = world_to_chunk(key[1], key[3])
        chunk = self.chunks.get(coord)
        renderer = self.renderers.get(coord)
        return bool(
            chunk is not None
            and renderer is not None
            and chunk.mesh_built
            and not chunk.dirty
        )

    def end_door_transition(
        self,
        lower: Iterable[int],
        *,
        dimension: str | None = None,
    ) -> bool:
        """Release one door mask, preserving removal masks until remesh."""

        selected = self.dimension if dimension is None else str(dimension)
        key = self._door_transition_key(selected, lower)
        touched: dict[ChunkCoord, set[DirtyFaceCell]] = {}
        for coord, transitions in tuple(self._door_transition_faces.items()):
            cells = transitions.pop(key, None)
            if cells is None:
                continue
            touched[coord] = cells
            if not transitions:
                self._door_transition_faces.pop(coord, None)

        if selected == self.dimension:
            lower_cell = (key[1], key[2], key[3])
            upper_cell = (key[1], key[2] + 1, key[3])
            door_still_exists = all(
                self.get_block(*cell) in DOOR_BLOCK_IDS
                for cell in (lower_cell, upper_cell)
            )
            # Mining/explosions may end the animation before their queued mesh
            # replaces the old slab.  Transfer the same cells to the ordinary
            # edit mask so a removed door cannot flash back into existence.
            if not door_still_exists:
                for coord, cells in touched.items():
                    chunk = self.chunks.get(coord)
                    if chunk is not None and chunk.dirty:
                        self._dirty_preview_faces.setdefault(coord, set()).update(cells)

        for coord in touched:
            self._refresh_dirty_preview(coord)
        return bool(touched)

    def _can_mesh(self, coord: ChunkCoord) -> bool:
        chunks = self.chunks
        return coord in chunks and all(
            neighbor in chunks for neighbor in self._neighbor_coords(coord)
        )

    @staticmethod
    def _neighbor_coords(coord: ChunkCoord) -> tuple[ChunkCoord, ...]:
        x, z = coord
        return tuple(
            (x + dx, z + dz)
            for dx in (-1, 0, 1)
            for dz in (-1, 0, 1)
            if dx or dz
        )

    @staticmethod
    def _geometry_edit_chunk_coords(x: int, z: int) -> set[ChunkCoord]:
        """Chunks whose faces or shared liquid corners can sample one cell."""

        return {
            world_to_chunk(wx, wz)
            for wx in (x - 1, x, x + 1)
            for wz in (z - 1, z, z + 1)
        }

    # ------------------------------------------------------------------
    # Block queries and edits
    # ------------------------------------------------------------------
    def has_direct_sky(self, world_x: int, y: int, world_z: int) -> bool:
        """Return whether a voxel has an unobstructed path to the Overworld sky.

        This intentionally treats leaves and all other occluding blocks as shade,
        while transparent/non-occluding blocks such as glass do not protect an
        undead mob from daylight.
        """

        if self.dimension != "overworld":
            return False
        x, z = math.floor(world_x), math.floor(world_z)
        for check_y in range(max(0, math.floor(y) + 1), CHUNK_HEIGHT):
            block_id = self.get_block(x, check_y, z)
            if block_id != AIR and get_block_type(block_id).occludes:
                return False
        return True

    def _portal_component(
        self,
        seed: tuple[int, int, int],
    ) -> set[tuple[int, int, int]]:
        if self.get_block(*seed) != NETHER_PORTAL:
            return set()
        pending = [tuple(map(int, seed))]
        found: set[tuple[int, int, int]] = set()
        while pending and len(found) <= 21 * 21:
            cell = pending.pop()
            if cell in found or self.get_block(*cell) != NETHER_PORTAL:
                continue
            found.add(cell)
            x, y, z = cell
            pending.extend(
                (
                    (x - 1, y, z),
                    (x + 1, y, z),
                    (x, y - 1, z),
                    (x, y + 1, z),
                    (x, y, z - 1),
                    (x, y, z + 1),
                )
            )
        return found

    def _portal_component_is_valid(
        self,
        cells: set[tuple[int, int, int]],
    ) -> bool:
        if not cells:
            return True
        xs = {cell[0] for cell in cells}
        ys = {cell[1] for cell in cells}
        zs = {cell[2] for cell in cells}
        if len(zs) == 1 and len(xs) >= 2:
            axis = "x"
            fixed = next(iter(zs))
            horizontal = xs
        elif len(xs) == 1 and len(zs) >= 2:
            axis = "z"
            fixed = next(iter(xs))
            horizontal = zs
        else:
            return False
        low, high = min(horizontal), max(horizontal)
        bottom, top = min(ys), max(ys)
        width, height = high - low + 1, top - bottom + 1
        if not 2 <= width <= 21 or not 3 <= height <= 21:
            return False

        expected = {
            ((h, y, fixed) if axis == "x" else (fixed, y, h))
            for h in range(low, high + 1)
            for y in range(bottom, top + 1)
        }
        if cells != expected:
            return False

        def frame_cell(h: int, y: int) -> tuple[int, int, int]:
            return (h, y, fixed) if axis == "x" else (fixed, y, h)

        if any(
            self.get_block(*frame_cell(h, bottom - 1)) != OBSIDIAN
            or self.get_block(*frame_cell(h, top + 1)) != OBSIDIAN
            for h in range(low, high + 1)
        ):
            return False
        return all(
            self.get_block(*frame_cell(edge, y)) == OBSIDIAN
            for edge in (low - 1, high + 1)
            for y in range(bottom, top + 1)
        )

    def _collapse_invalid_portals_near(self, x: int, y: int, z: int) -> int:
        if getattr(self, "_collapsing_portal", False):
            return 0
        seeds = (
            (x - 1, y, z),
            (x + 1, y, z),
            (x, y - 1, z),
            (x, y + 1, z),
            (x, y, z - 1),
            (x, y, z + 1),
        )
        checked: set[tuple[int, int, int]] = set()
        invalid: set[tuple[int, int, int]] = set()
        for seed in seeds:
            if seed in checked or self.get_block(*seed) != NETHER_PORTAL:
                continue
            component = self._portal_component(seed)
            checked.update(component)
            if not self._portal_component_is_valid(component):
                invalid.update(component)
        if not invalid:
            return 0
        self._collapsing_portal = True
        try:
            return self.set_blocks(
                (px, py, pz, AIR, 0) for px, py, pz in sorted(invalid)
            )
        finally:
            self._collapsing_portal = False

    def place_fluid_source(
        self,
        world_x: int,
        y: int,
        world_z: int,
        block_id: int,
    ) -> bool:
        """Place one bucket source and enqueue bounded Minecraft-like flow.

        The save format stores block IDs rather than Vanilla's full fluid-state
        lattice, so flowing cells use a runtime depth map while their visible
        WATER/LAVA blocks remain ordinary persisted edits.
        """

        fluid = int(block_id)
        if fluid not in (WATER, LAVA):
            return False
        if fluid == WATER and self.dimension == "nether":
            # Callers use the false result plus the active dimension to show the
            # familiar fizz/evaporation result and return an empty bucket.
            return False

        x, voxel_y, z = math.floor(world_x), math.floor(y), math.floor(world_z)
        if not 0 <= voxel_y < CHUNK_HEIGHT:
            return False
        existing = self.get_block(x, voxel_y, z)
        # Reusing a filled bucket on an identical source is a true no-op.  The
        # interaction layer consumes the bucket only when this method reports
        # success, so returning False keeps both source and held bucket intact.
        if existing == fluid and self.is_fluid_source(x, voxel_y, z, fluid):
            return False
        opposite = LAVA if fluid == WATER else WATER
        if existing == opposite:
            return self._solidify_fluid_contact(
                x,
                voxel_y,
                z,
                fluid,
                incoming_is_source=True,
                falling=False,
            )
        washable = fluid == WATER and existing in _WATER_WASHABLE_BLOCKS
        if existing not in (AIR, FIRE, fluid) and not washable:
            return False
        if (existing in (AIR, FIRE) or washable) and not self.set_block(x, voxel_y, z, fluid, 0):
            return False

        source = (x, voxel_y, z, fluid)
        self._fluid_sources[self.dimension].add(source)
        self._queue_fluid(x, voxel_y, z, fluid, 0)
        if fluid == WATER:
            self._get_water_drain_state().revision += 1
        return True

    def fluid_depth_at(
        self,
        world_x: float | int,
        y: float | int,
        world_z: float | int,
        fluid: int | None = None,
    ) -> int | None:
        """Return the persisted flow depth (0..7) for a visible liquid cell.

        Generated oceans/lava seas predate the runtime depth lattice and are
        intentionally interpreted as depth-zero sources.  None means the
        requested cell does not contain the requested liquid.
        """

        x = math.floor(world_x)
        voxel_y = math.floor(y)
        z = math.floor(world_z)
        visible = self.get_block(x, voxel_y, z)
        if visible not in (WATER, LAVA):
            return None
        if fluid is not None and visible != int(fluid):
            return None
        depths_by_dimension = getattr(self, "_fluid_best_depth", {})
        depths = depths_by_dimension.get(self.dimension, {})
        depth = depths.get((x, voxel_y, z, visible), 0)
        return max(0, min(_FLUID_MAX_LEVEL, int(depth)))

    def fluid_level_at(
        self,
        world_x: float | int,
        y: float | int,
        world_z: float | int,
        fluid: int | None = None,
    ) -> int | None:
        """Compatibility alias for fluid_depth_at."""

        return self.fluid_depth_at(world_x, y, world_z, fluid)

    def fluid_height_at(
        self,
        world_x: float | int,
        y: float | int,
        world_z: float | int,
        fluid: int | None = None,
    ) -> float:
        """Return the cell-local liquid fill height in the 1/9..1 range."""

        x = math.floor(world_x)
        voxel_y = math.floor(y)
        z = math.floor(world_z)
        visible = self.get_block(x, voxel_y, z)
        depth = self.fluid_depth_at(x, voxel_y, z, fluid)
        if depth is None:
            return 0.0
        # A liquid underneath another cell of the same type is volumetrically
        # full.  Only the exposed top of a column uses the stepped 8/9..1/9
        # Minecraft surface levels.
        if self.get_block(x, voxel_y + 1, z) == visible:
            return 1.0
        return (8.0 - float(depth)) / 9.0

    def fluid_surface_y_at(
        self,
        world_x: float | int,
        y: float | int,
        world_z: float | int,
        fluid: int | None = None,
    ) -> float | None:
        """Return the surface at the exact X/Z point, or None outside liquid."""

        height = self.fluid_height_at(world_x, y, world_z, fluid)
        if height <= 0.0:
            return None
        x, voxel_y, z = math.floor(world_x), math.floor(y), math.floor(world_z)
        block_id = self.get_block(x, voxel_y, z)
        corners = fluid_corner_heights(
            self.get_block, self.fluid_height_at, x, voxel_y, z, block_id
        )
        height = fluid_surface_height(
            corners, float(world_x) - x, float(world_z) - z
        )
        return math.floor(y) + height

    def fluid_overlap_fraction(
        self,
        minimum: Iterable[float],
        maximum: Iterable[float],
        fluid: int | None = None,
    ) -> float:
        """Return how much of an axis-aligned box is occupied by liquid.

        The result is a volume fraction in 0..1. Both liquids use the same
        surface triangles as the renderer.
        """

        min_x, min_y, min_z = (float(value) for value in minimum)
        max_x, max_y, max_z = (float(value) for value in maximum)
        size_x = max_x - min_x
        size_y = max_y - min_y
        size_z = max_z - min_z
        if size_x <= 0.0 or size_y <= 0.0 or size_z <= 0.0:
            return 0.0
        volume = size_x * size_y * size_z
        requested = None if fluid is None else int(fluid)
        if requested is not None and requested not in (WATER, LAVA):
            return 0.0

        overlap = 0.0
        epsilon = 1e-9
        for x in range(math.floor(min_x), math.floor(max_x - epsilon) + 1):
            overlap_x = max(0.0, min(max_x, x + 1.0) - max(min_x, float(x)))
            if overlap_x <= 0.0:
                continue
            for z in range(math.floor(min_z), math.floor(max_z - epsilon) + 1):
                overlap_z = max(
                    0.0,
                    min(max_z, z + 1.0) - max(min_z, float(z)),
                )
                if overlap_z <= 0.0:
                    continue
                for voxel_y in range(
                    math.floor(min_y),
                    math.floor(max_y - epsilon) + 1,
                ):
                    block_id = self.get_block(x, voxel_y, z)
                    if block_id not in (WATER, LAVA):
                        continue
                    if requested is not None and block_id != requested:
                        continue
                    corners = fluid_corner_heights(
                        self.get_block, self.fluid_height_at, x, voxel_y, z,
                        block_id,
                    )
                    overlap += fluid_box_overlap_volume(
                        corners,
                        max(min_x, float(x)) - x,
                        min_y - voxel_y,
                        max(min_z, float(z)) - z,
                        min(max_x, x + 1.0) - x,
                        max_y - voxel_y,
                        min(max_z, z + 1.0) - z,
                    )
        return max(0.0, min(1.0, overlap / volume))

    def fluid_current_at(
        self,
        world_x: float | int,
        y: float | int,
        world_z: float | int,
        fluid: int | None = None,
    ) -> tuple[float, float, float]:
        """Return a normalized Minecraft-like downhill liquid current vector."""

        x = math.floor(world_x)
        voxel_y = math.floor(y)
        z = math.floor(world_z)
        block_id = self.get_block(x, voxel_y, z)
        if block_id not in (WATER, LAVA):
            return (0.0, 0.0, 0.0)
        if fluid is not None and block_id != int(fluid):
            return (0.0, 0.0, 0.0)

        center_surface = voxel_y + self.fluid_height_at(
            x, voxel_y, z, block_id
        )
        current_x = 0.0
        current_z = 0.0
        for dx, dz in _CARDINAL_NEIGHBORS:
            neighbor_x, neighbor_z = x + dx, z + dz
            neighbor = self.get_block(neighbor_x, voxel_y, neighbor_z)
            if neighbor == block_id:
                target_surface = voxel_y + self.fluid_height_at(
                    neighbor_x, voxel_y, neighbor_z, block_id
                )
            elif neighbor in (AIR, FIRE):
                # An open edge (including the lip of a waterfall) is lower than
                # even a depth-seven surface and therefore pulls the current.
                target_surface = float(voxel_y)
            else:
                continue
            downhill = max(0.0, center_surface - target_surface)
            current_x += dx * downhill
            current_z += dz * downhill

        current_y = 0.0
        key = (x, voxel_y, z, block_id)
        depths = getattr(self, "_fluid_best_depth", {}).get(self.dimension, {})
        sources = getattr(self, "_fluid_sources", {}).get(self.dimension, set())
        if (
            key in depths
            and key not in sources
            and self.get_block(x, voxel_y - 1, z) == block_id
            and self.get_block(x, voxel_y + 1, z) == block_id
        ):
            current_y = -0.45

        length = math.sqrt(
            current_x * current_x
            + current_y * current_y
            + current_z * current_z
        )
        if length <= 1e-9:
            return (0.0, 0.0, 0.0)
        return (
            current_x / length,
            current_y / length,
            current_z / length,
        )

    def remove_fluid_source(
        self,
        world_x: int,
        y: int,
        world_z: int,
        block_id: int,
    ) -> bool:
        """Fill a bucket from a matching visible fluid cell."""

        fluid = int(block_id)
        x, voxel_y, z = math.floor(world_x), math.floor(y), math.floor(world_z)
        if fluid not in (WATER, LAVA) or self.get_block(x, voxel_y, z) != fluid:
            return False
        if not self.is_fluid_source(x, voxel_y, z, fluid):
            return False
        changed = self.set_block(x, voxel_y, z, AIR, 0)
        if changed:
            self._rebuild_fluid_flows(fluid)
            self._wake_adjacent_fluids(x, voxel_y, z)
        return changed

    def _forget_fluid_cell(
        self, x: int, y: int, z: int, previous_fluid: int | None = None,
    ) -> None:
        water_key = (int(x), int(y), int(z), WATER)
        had_water = (previous_fluid == WATER
                     or water_key in self._fluid_best_depth[self.dimension]
                     or water_key in self._fluid_sources[self.dimension])
        for fluid in (WATER, LAVA):
            key = (int(x), int(y), int(z), fluid)
            self._fluid_sources[self.dimension].discard(key)
            self._fluid_best_depth[self.dimension].pop(key, None)
        if had_water and not getattr(self, "_water_drain_active", False):
            drain = self._get_water_drain_state()
            drain.revision += 1
            drain.verified.clear()
            self._queue_water_drain_neighbors(x, y, z)

    def _get_water_drain_state(self) -> _WaterDrainState:
        states = getattr(self, "_water_drain_states", None)
        if states is None:
            states = self._water_drain_states = {}
        state = states.get(self.dimension)
        if state is None:
            state = states[self.dimension] = _WaterDrainState()
        return state

    def _queue_water_drain_cell(self, cell: tuple[int, int, int]) -> None:
        drain = self._get_water_drain_state()
        key = (*cell, WATER)
        if (key in self._fluid_best_depth[self.dimension]
                and key not in self._fluid_sources[self.dimension]
                and cell not in drain.queued):
            drain.queue.append(cell)
            drain.queued.add(cell)

    def _queue_water_drain_neighbors(self, x: int, y: int, z: int) -> None:
        # Upstream neighbors also need a chance to refill a removed flow cell.
        # Every newly scheduled neighbor belongs to the next tick's wave.
        for dx, dy, dz in ((0, -1, 0), (0, 1, 0), (-1, 0, 0),
                           (1, 0, 0), (0, 0, -1), (0, 0, 1)):
            self._queue_water_drain_cell((int(x) + dx, int(y) + dy, int(z) + dz))

    def _search_water_support(self, cell: tuple[int, int, int], budget: int):
        """Find a remaining source using at most ``budget`` small node visits.

        Reverse vertical edges cost zero and reverse horizontal edges cost
        one. A zero/one breadth-first search therefore finds the source that
        actually supplies the strongest level, including another source whose
        route is longer than the source just removed. It never guesses a
        source from a falling cell's depth zero.
        """
        drain = self._get_water_drain_state()
        search = drain.search
        if search is None or search.cell != cell or search.revision != drain.revision:
            search = drain.search = _WaterSupportSearch(cell, drain.revision)
            search.frontier.append((cell, 0))
            search.distances[cell] = 0
        depths = self._fluid_best_depth[self.dimension]
        used = 0
        while search.frontier and used < budget:
            position, distance = search.frontier.popleft()
            used += 1
            if search.distances.get(position) != distance:
                continue
            x, y, z = position
            if not self._fluid_cell_loaded(x, z):
                search.deferred = True
                continue
            if self.get_block(x, y, z) != WATER:
                continue
            if self.is_fluid_source(x, y, z, WATER):
                drain.search = None
                return distance, used
            neighbors = [((x, y + 1, z), distance)] if y + 1 < CHUNK_HEIGHT else []
            if distance < _FLUID_MAX_LEVEL:
                for dx, dz in _CARDINAL_NEIGHBORS:
                    nx, nz = x + dx, z + dz
                    if not self._fluid_cell_loaded(nx, nz):
                        # Only a known persisted flow can be an unloaded parent.
                        # An unseen AIR placeholder must never erase that path.
                        if (nx, y, nz, WATER) in depths:
                            search.deferred = True
                        continue
                    if self.get_block(nx, y, nz) != WATER:
                        continue
                    below = self.get_block(nx, y - 1, nz) if y > 0 else STONE
                    if (below in (AIR, FIRE) or below in _WATER_WASHABLE_BLOCKS
                            or (below == WATER and (nx, y - 1, nz, WATER) in depths)):
                        # Falling columns spread only at their terminal cell.
                        continue
                    neighbors.append(((nx, y, nz), distance + 1))
            for neighbor, candidate in neighbors:
                if candidate >= search.distances.get(neighbor, 8):
                    continue
                search.distances[neighbor] = candidate
                if candidate == distance:
                    search.frontier.appendleft((neighbor, candidate))
                else:
                    search.frontier.append((neighbor, candidate))
        if search.frontier:
            return "pending", used
        drain.search = None
        return ("deferred" if search.deferred else None), used

    def _update_water_drainage(self) -> None:
        drain = self._get_water_drain_state()
        remaining = _WATER_SUPPORT_NODES_PER_TICK
        # Freeze the wave boundary before editing: a seven-block stream cannot
        # disappear in the one tick that removes its first neighbor.
        wave_size = min(len(drain.queue), _FLUID_STEPS_PER_TICK)
        self._water_drain_active = True
        previous_rebuild = getattr(self, "_fluid_rebuild_active", False)
        self._fluid_rebuild_active = True
        try:
            for _ in range(wave_size):
                cell = drain.queue[0]
                key = (*cell, WATER)
                depths = self._fluid_best_depth[self.dimension]
                if not self._fluid_cell_loaded(cell[0], cell[2]):
                    drain.queue.rotate(-1)
                    continue
                if key not in depths or self.get_block(*cell) != WATER:
                    drain.queue.popleft()
                    drain.queued.discard(cell)
                    drain.search = None
                    continue
                supported_depth, used = self._search_water_support(cell, remaining)
                remaining -= used
                if supported_depth == "pending":
                    break
                drain.queue.popleft()
                drain.queued.discard(cell)
                if supported_depth == "deferred":
                    self._queue_water_drain_cell(cell)
                elif supported_depth is None:
                    if self.set_block(*cell, AIR, 0):
                        self._queue_water_drain_neighbors(*cell)
                else:
                    previous_depth = depths[key]
                    if supported_depth != previous_depth:
                        depths[key] = supported_depth
                        self._mark_fluid_geometry_dirty(*cell)
                        self._world_revision += 1
                        self._save_dirty = True
                        self._queue_water_drain_neighbors(*cell)
                    drain.verified.add(cell)
                    # A removed interior cell can refill from this proven live
                    # branch while the disconnected downstream branch drains.
                    self._queue_fluid(*cell, WATER, supported_depth, force=True)
                if remaining <= 0:
                    break
        finally:
            self._water_drain_active = False
            self._fluid_rebuild_active = previous_rebuild
        if not drain.queue:
            drain.search = None
            drain.verified.clear()

    def _mark_fluid_geometry_dirty(self, x: int, y: int, z: int) -> None:
        """Invalidate level-aware geometry after a depth-only state change."""

        chunks = getattr(self, "chunks", None)
        if not isinstance(chunks, dict):
            return
        voxel_x, voxel_y, voxel_z = int(x), int(y), int(z)
        affected = self._geometry_edit_chunk_coords(voxel_x, voxel_z)

        for affected_coord in affected:
            chunk = chunks.get(affected_coord)
            if chunk is None or not hasattr(chunk, "revision"):
                continue
            chunk.revision += 1
            chunk.dirty = True
            if (
                bool(getattr(chunk, "render_requested", False))
                and hasattr(self, "_mesh_queued")
                and self._can_mesh(affected_coord)
            ):
                self._request_mesh(affected_coord, priority=True)
        if hasattr(self, "_dirty_preview_faces") and hasattr(self, "renderers"):
            self._show_dirty_preview_for_edit(voxel_x, voxel_y, voxel_z)

    def is_fluid_source(self, x: int, y: int, z: int, fluid: int) -> bool:
        """Identify bucket/static sources without mistaking falling depth-0 flow."""

        key = (int(x), int(y), int(z), int(fluid))
        return (
            key in self._fluid_sources[self.dimension]
            or key not in self._fluid_best_depth[self.dimension]
        )

    def _queue_fluid(
        self,
        x: int,
        y: int,
        z: int,
        fluid: int,
        depth: int,
        *,
        force: bool = False,
    ) -> None:
        key = (int(x), int(y), int(z), int(fluid))
        best = self._fluid_best_depth[self.dimension].get(key)
        if best is not None and best <= int(depth) and not force:
            return
        queued_depth = min(int(depth), best) if best is not None else int(depth)
        self._fluid_best_depth[self.dimension][key] = queued_depth
        self._fluid_queues[self.dimension].append((*key, queued_depth))
        if fluid == WATER and best is None:
            self._get_water_drain_state().revision += 1
        if best is None or queued_depth < best:
            self._mark_fluid_geometry_dirty(*key[:3])
            if hasattr(self, "_world_revision"):
                self._world_revision += 1
            if hasattr(self, "_save_dirty"):
                self._save_dirty = True

    def _rebuild_fluid_flows(self, fluid: int) -> None:
        """Revalidate water progressively; rebuild lava from its live sources.

        Water retains visible flow until its source-outward frontier reaches
        it. Naturally generated source blocks are never erased by the frontier.
        """

        dimension = self.dimension
        target = int(fluid)
        sources = self._fluid_sources[dimension]
        best_depth = self._fluid_best_depth[dimension]
        if target == WATER:
            # _forget_fluid_cell seeds the changed cell's immediate neighbors.
            # Retain their visible blocks and saved depths until their own
            # scheduled wave has established whether another source feeds them.
            for x, y, z, source_fluid in tuple(sources):
                if source_fluid == WATER:
                    self._queue_fluid(x, y, z, WATER, 0, force=True)
            return
        flow_cells = [
            key
            for key in tuple(best_depth)
            if key[3] == target and key not in sources
        ]
        self._fluid_queues[dimension] = deque(
            entry
            for entry in self._fluid_queues[dimension]
            if entry[3] != target
        )
        for key in tuple(best_depth):
            if key[3] == target:
                best_depth.pop(key, None)
        for x, y, z, _fluid in flow_cells:
            if self._fluid_cell_loaded(x, z) and self.get_block(x, y, z) == target:
                self.set_block(x, y, z, AIR, 0)
            elif not self._fluid_cell_loaded(x, z):
                self._record_unloaded_edit(x, y, z, AIR, 0)
        for x, y, z, source_fluid in tuple(sources):
            if source_fluid != target:
                continue
            if self._fluid_cell_loaded(x, z) and self.get_block(x, y, z) != target:
                sources.discard((x, y, z, source_fluid))
                continue
            self._queue_fluid(x, y, z, target, 0)

    def _record_unloaded_edit(
        self,
        x: int,
        y: int,
        z: int,
        block_id: int,
        rotation: int = 0,
    ) -> bool:
        """Persist an edit for a chunk that is intentionally not resident."""

        key = (int(x), int(y), int(z))
        value = (int(block_id), int(rotation) & 3)
        if self.modifications.get(key) == value:
            return False
        coord = world_to_chunk(key[0], key[2])
        self.modifications[key] = value
        self._modifications_by_chunk[coord][key] = value
        self._world_revision += 1
        self._save_dirty = True
        return True

    def _wake_adjacent_fluids(self, x: int, y: int, z: int) -> None:
        """Requeue nearby static/settled fluid after a block is removed."""

        for dx, dy, dz in (
            (-1, 0, 0),
            (1, 0, 0),
            (0, -1, 0),
            (0, 1, 0),
            (0, 0, -1),
            (0, 0, 1),
        ):
            nx, ny, nz = int(x) + dx, int(y) + dy, int(z) + dz
            fluid = self.get_block(nx, ny, nz)
            if fluid not in (WATER, LAVA):
                continue
            key = (nx, ny, nz, fluid)
            if key not in self._fluid_best_depth[self.dimension]:
                # Generated ocean/lava cells and saved untracked source blocks
                # are static sources, not level-zero falling flow.
                self._fluid_sources[self.dimension].add(key)
            depth = self._fluid_best_depth[self.dimension].get(key, 0)
            self._queue_fluid(nx, ny, nz, fluid, depth, force=True)

    def _fluid_cell_loaded(self, x: int, z: int) -> bool:
        """Return whether a fluid cell can be read without an AIR placeholder."""

        chunks = getattr(self, "chunks", None)
        if not isinstance(chunks, dict):
            # Dictionary-backed focused test hosts do not run the streamer.
            return True
        return world_to_chunk(int(x), int(z)) in chunks

    def _solidify_fluid_contact(
        self,
        x: int,
        y: int,
        z: int,
        incoming_fluid: int,
        *,
        incoming_is_source: bool,
        falling: bool,
        origin: tuple[int, int, int] | None = None,
    ) -> bool:
        existing = self.get_block(x, y, z)
        if {existing, incoming_fluid} != {WATER, LAVA}:
            return False

        # Horizontal contact always replaces the lava cell, independent of
        # whether water or lava happens to win this frame's queue ordering.
        # Falling lava instead solidifies in the water cell below as stone.
        if falling and incoming_fluid == LAVA and existing == WATER:
            result = STONE
            result_cell = (int(x), int(y), int(z))
        else:
            if existing == LAVA:
                result_cell = (int(x), int(y), int(z))
                lava_is_source = self.is_fluid_source(x, y, z, LAVA)
            elif incoming_fluid == LAVA and origin is not None:
                result_cell = tuple(map(int, origin))
                lava_is_source = incoming_is_source
            else:
                # Direct bucket placement into an opposite source has no
                # separate origin cell; the contacted cell becomes the result.
                result_cell = (int(x), int(y), int(z))
                lava_is_source = incoming_is_source
            result = OBSIDIAN if lava_is_source else COBBLESTONE
        replaced_fluid = self.get_block(*result_cell)
        previous_contact_state = getattr(self, "_fluid_contact_active", False)
        self._fluid_contact_active = True
        try:
            changed = self.set_block(*result_cell, result, 0)
        finally:
            self._fluid_contact_active = previous_contact_state
        if changed and replaced_fluid in (WATER, LAVA):
            self._schedule_fluid_rebuild(replaced_fluid)
        return changed

    def _schedule_fluid_rebuild(self, fluid: int) -> None:
        pending = getattr(self, "_fluid_rebuild_pending", None)
        if pending is None:
            pending = {name: set() for name in ("overworld", "nether", "end")}
            self._fluid_rebuild_pending = pending
        pending[self.dimension].add(int(fluid))
        if not (
            getattr(self, "_fluid_update_active", False)
            or getattr(self, "_fluid_rebuild_active", False)
        ):
            self._drain_fluid_rebuilds()

    def _drain_fluid_rebuilds(self) -> None:
        pending_by_dimension = getattr(self, "_fluid_rebuild_pending", None)
        if pending_by_dimension is None:
            return
        pending = pending_by_dimension[self.dimension]
        if getattr(self, "_fluid_rebuild_active", False):
            return
        self._fluid_rebuild_active = True
        try:
            while pending:
                fluid = min(pending)
                pending.discard(fluid)
                self._rebuild_fluid_flows(fluid)
        finally:
            self._fluid_rebuild_active = False

    def _update_fluids(self) -> None:
        elapsed = self._fluid_elapsed[self.dimension]
        dt = min(max(float(time.dt), 0.0), 0.25)
        ready: set[int] = set()
        for fluid in (WATER, LAVA):
            elapsed[fluid] += dt
            interval = _FLUID_TICK_SECONDS[self.dimension][fluid]
            if elapsed[fluid] >= interval:
                elapsed[fluid] %= interval
                ready.add(fluid)
        if not ready:
            return
        if WATER in ready:
            self._update_water_drainage()
        queue = self._fluid_queues[self.dimension]
        best_depth = self._fluid_best_depth[self.dimension]
        scan_count = len(queue)
        processed = 0
        vertical_mutations_remaining = _FLUID_VERTICAL_MUTATIONS_PER_TICK
        # Reserve one remaining step for each ready fluid type not yet served.
        # Without this, a large prefix of repeatedly border-deferred WATER
        # entries can consume the whole per-frame budget before a ready LAVA
        # source near the tail gets its turn.
        unserved = {entry[3] for entry in queue if entry[3] in ready}
        self._fluid_update_active = True
        try:
            for _ in range(scan_count):
                x, y, z, fluid, depth = queue.popleft()
                if fluid not in ready:
                    queue.append((x, y, z, fluid, depth))
                    continue
                if not self._fluid_cell_loaded(x, z):
                    # Keep persisted work alive across chunk unloads and
                    # dimension travel.  Reading an unloaded chunk as AIR
                    # would silently erase its source/depth lifecycle.
                    queue.append((x, y, z, fluid, depth))
                    continue
                key = (x, y, z, fluid)
                if best_depth.get(key) != depth:
                    continue
                if self.get_block(x, y, z) != fluid:
                    best_depth.pop(key, None)
                    self._fluid_sources[self.dimension].discard(key)
                    self._save_dirty = True
                    continue
                if fluid == WATER:
                    drainage = self._get_water_drain_state()
                    if (drainage.queue
                            and (x, y, z) not in drainage.verified
                            and not self.is_fluid_source(x, y, z, WATER)):
                        # An orphaned fringe must not grow or refill the
                        # bucketed source while its drainage wave approaches.
                        queue.append((x, y, z, fluid, depth))
                        continue

                slots_left = _FLUID_STEPS_PER_TICK - processed
                if slots_left <= 0 or (
                    fluid not in unserved and slots_left <= len(unserved)
                ):
                    queue.append((x, y, z, fluid, depth))
                    continue
                processed += 1
                unserved.discard(fluid)
                incoming_is_source = self.is_fluid_source(x, y, z, fluid)

                # Fluids prefer falling and do not spend horizontal range
                # while descending.  Walk through persisted/tracked cells of
                # the same column as well as new AIR, then spread only from
                # the true terminal.  This is essential after VXFL1 restore.
                descent_deferred = False
                while y > 0:
                    below = (x, y - 1, z)
                    below_id = self.get_block(*below)
                    if below_id == fluid:
                        below_key = (*below, fluid)
                        below_depth = best_depth.get(below_key)
                        if below_depth is None:
                            # A generated/untracked liquid is a static source,
                            # not part of this persisted falling chain.
                            break
                        if (fluid == WATER and drainage.queue
                                and (x, y - 1, z) not in drainage.verified
                                and below_depth < depth):
                            # This column may still hold a stronger level from
                            # a removed source. Verify that level before it can
                            # extend the new source's horizontal reach.
                            self._queue_water_drain_cell((x, y - 1, z))
                            queue.append((x, y, z, fluid, depth))
                            descent_deferred = True
                            break
                        y -= 1
                        key = below_key
                        propagated_depth = min(depth, below_depth)
                        if propagated_depth != below_depth:
                            best_depth[key] = propagated_depth
                            self._mark_fluid_geometry_dirty(x, y, z)
                            self._world_revision += 1
                            self._save_dirty = True
                        depth = propagated_depth
                        incoming_is_source = (
                            below_key in self._fluid_sources[self.dimension]
                        )
                        if fluid == WATER and drainage.queue:
                            drainage.verified.add((x, y, z))
                        continue
                    if below_id not in (AIR, FIRE) and not (
                            fluid == WATER and below_id in _WATER_WASHABLE_BLOCKS):
                        break
                    if vertical_mutations_remaining <= 0:
                        queue.append((x, y, z, fluid, depth))
                        descent_deferred = True
                        break
                    if not self.set_block(*below, fluid, 0):
                        # The cell may have changed between the read and write.
                        # Retry this terminal cell rather than spreading over
                        # what was observed as open air.
                        queue.append((x, y, z, fluid, depth))
                        descent_deferred = True
                        break
                    y -= 1
                    key = (x, y, z, fluid)
                    best_depth[key] = depth
                    if fluid == WATER:
                        self._get_water_drain_state().revision += 1
                        if drainage.queue:
                            drainage.verified.add((x, y, z))
                    self._fluid_sources[self.dimension].discard(key)
                    self._save_dirty = True
                    incoming_is_source = False
                    vertical_mutations_remaining -= 1
                if descent_deferred:
                    continue
                if y > 0:
                    below = (x, y - 1, z)
                    if self._solidify_fluid_contact(
                        *below,
                        fluid,
                        incoming_is_source=incoming_is_source,
                        falling=True,
                        origin=(x, y, z),
                    ):
                        continue

                if depth >= _FLUID_MAX_LEVEL:
                    continue
                level_drop = (
                    2
                    if fluid == LAVA and self.dimension != "nether"
                    else 1
                )
                next_depth = depth + level_drop
                if next_depth > _FLUID_MAX_LEVEL:
                    continue
                deferred_border = False
                for dx, dz in _CARDINAL_NEIGHBORS:
                    target = (x + dx, y, z + dz)
                    if not self._fluid_cell_loaded(target[0], target[2]):
                        deferred_border = True
                        continue
                    target_id = self.get_block(*target)
                    if target_id in (AIR, FIRE) or (
                            fluid == WATER and target_id in _WATER_WASHABLE_BLOCKS):
                        if self.set_block(*target, fluid, 0):
                            self._queue_fluid(*target, fluid, next_depth)
                            if fluid == WATER and drainage.queue:
                                drainage.verified.add(target)
                    elif target_id == fluid:
                        # A newly placed source or a shorter route must lower
                        # an already visible non-source flow cell.
                        target_key = (*target, fluid)
                        if (
                            target_key in best_depth
                            and target_key
                            not in self._fluid_sources[self.dimension]
                        ):
                            prove_branch = (fluid == WATER and drainage.queue
                                            and target not in drainage.verified)
                            if prove_branch and best_depth[target_key] < next_depth:
                                self._queue_water_drain_cell(target)
                            else:
                                self._queue_fluid(*target, fluid, next_depth,
                                                  force=bool(prove_branch))
                                if prove_branch:
                                    drainage.verified.add(target)
                    else:
                        self._solidify_fluid_contact(
                            *target,
                            fluid,
                            incoming_is_source=incoming_is_source,
                            falling=False,
                            origin=(x, y, z),
                        )
                if (
                    deferred_border
                    and self.get_block(x, y, z) == fluid
                    and best_depth.get(key) == depth
                ):
                    queue.append((x, y, z, fluid, depth))
        finally:
            # Contact reactions can schedule rebuilds from inside the update.
            # Always leave the guard flags consistent, including when a block
            # backend raises, and drain work only after exiting update mode.
            self._fluid_update_active = False
            self._drain_fluid_rebuilds()

    def _get_fire_simulation(self) -> WorldFireSimulation:
        fire = getattr(self, "_fire_simulation", None)
        if fire is None:
            fire = self._fire_simulation = WorldFireSimulation(self)
        return fire

    def ignite_fire(self, position: tuple[int, int, int]) -> bool:
        """Ignite an exposed loaded cell; fuel burns after sustained exposure."""

        return self._get_fire_simulation().ignite(position)

    def extinguish_fire(self, position: tuple[int, int, int]) -> bool:
        return self._get_fire_simulation().extinguish(position)

    def active_fire_positions(self) -> tuple[tuple[int, int, int], ...]:
        return self._get_fire_simulation().active_positions()

    def active_fire_visual_states(self):
        return self._get_fire_simulation().visual_states()

    def _get_falling_simulation(self) -> FallingBlockSimulation:
        simulation = getattr(self, "_falling_simulation", None)
        if simulation is None:
            simulation = self._falling_simulation = FallingBlockSimulation(self)
        return simulation

    def active_falling_blocks(self):
        return self._get_falling_simulation().active_blocks()

    def _flush_falling_blocks(self, coords=None) -> None:
        simulation = getattr(self, "_falling_simulation", None)
        if simulation is not None:
            selected = None if coords is None else tuple(coords)
            simulation.flush_active_to_world(selected)
            if any(
                selected is None or world_to_chunk(body.x, body.z) in selected
                for body in simulation.active_blocks()
            ):
                # A refused recovery must stop before an edit snapshot or a
                # chunk clear can discard the only remaining material owner.
                raise RuntimeError("Falling blocks could not be preserved before saving or unloading")

    def set_falling_block_recovery_callback(self, callback) -> None:
        self._get_falling_simulation().recovery_callback = callback

    def _get_leaf_decay_simulation(self) -> LeafDecaySimulation:
        simulation = getattr(self, "_leaf_decay_simulation", None)
        if simulation is None:
            simulation = self._leaf_decay_simulation = LeafDecaySimulation(self)
        return simulation

    def set_leaf_decay_callback(self, callback) -> None:
        self._get_leaf_decay_simulation().on_decay = callback

    def _get_chorus_support_simulation(self) -> ChorusSupportSimulation:
        simulation = getattr(self, "_chorus_support_simulation", None)
        if simulation is None:
            simulation = self._chorus_support_simulation = ChorusSupportSimulation(self)
        return simulation

    def set_chorus_collapse_callback(self, callback) -> None:
        self._get_chorus_support_simulation().on_collapse = callback

    def set_block_change_callback(self, callback) -> None:
        """Observe committed block changes, including environment changes."""
        self._block_change_callback = callback

    def _notify_block_simulations(self, position, previous, current) -> None:
        for name in ("_fire_simulation", "_falling_simulation", "_leaf_decay_simulation", "_chorus_support_simulation"):
            simulation = getattr(self, name, None)
            if simulation is not None:
                simulation.on_block_changed(position, previous, current)

    def set_fire_tnt_callback(
        self, callback: Callable[[tuple[int, int, int]], bool] | None
    ) -> None:
        """Prime burning TNT through the shared explosion lifecycle."""

        self._get_fire_simulation().tnt_callback = callback

    def get_block(
        self, world_x: float | int, y: float | int, world_z: float | int
    ) -> int:
        voxel_x = math.floor(world_x)
        voxel_y = math.floor(y)
        voxel_z = math.floor(world_z)
        if voxel_y < 0:
            return BEDROCK if GENERATE_BEDROCK and self.dimension != "end" else AIR
        if voxel_y >= CHUNK_HEIGHT:
            return AIR
        chunk_x = voxel_x // CHUNK_SIZE_X
        chunk_z = voxel_z // CHUNK_SIZE_Z
        coord = (chunk_x, chunk_z)
        chunk = self.chunks.get(coord)
        if chunk is None:
            return AIR
        local_x = voxel_x - chunk_x * CHUNK_SIZE_X
        local_z = voxel_z - chunk_z * CHUNK_SIZE_Z
        index = voxel_y + CHUNK_HEIGHT * local_z + _CHUNK_STRIDE_X * local_x
        return chunk.blocks[index]

    def get_rotation(self, world_x: int, y: int, world_z: int) -> int:
        voxel_y = math.floor(y)
        if not 0 <= voxel_y < CHUNK_HEIGHT:
            return 0
        voxel_x = math.floor(world_x)
        voxel_z = math.floor(world_z)
        chunk_x = voxel_x // CHUNK_SIZE_X
        chunk_z = voxel_z // CHUNK_SIZE_Z
        coord = (chunk_x, chunk_z)
        chunk = self.chunks.get(coord)
        if chunk is None:
            return 0
        local_x = voxel_x - chunk_x * CHUNK_SIZE_X
        local_z = voxel_z - chunk_z * CHUNK_SIZE_Z
        index = voxel_y + CHUNK_HEIGHT * local_z + _CHUNK_STRIDE_X * local_x
        return chunk.rotations[index] & 3

    def compare_and_set_block_in_dimension(
        self,
        dimension: str,
        world_x: int,
        y: int,
        world_z: int,
        expected_block_id: int,
        replacement_block_id: int,
        rotation: int = 0,
    ) -> bool:
        """Conditionally edit a loaded or persisted dimension without switching.

        Unloaded terrain is intentionally changed only when its edit map has an
        explicit current record.  Priming TNT creates exactly such an AIR
        record, so clean shutdown can restore inactive fuses while never
        guessing at generated terrain or overwriting a later player edit.
        """

        selected = str(dimension).strip().lower()
        state = self._dimension_states.get(selected)
        voxel = (int(world_x), int(y), int(world_z))
        if state is None or not 0 <= voxel[1] < CHUNK_HEIGHT:
            return False
        expected = int(expected_block_id)
        replacement = get_block_type(int(replacement_block_id))
        coord = world_to_chunk(voxel[0], voxel[2])

        if selected == self.dimension and coord in self.chunks:
            current = int(self.get_block(*voxel))
            if current == replacement.block_id:
                return True
            if current != expected:
                return False
            return bool(
                self.set_block(
                    *voxel,
                    replacement.block_id,
                    int(rotation),
                )
            )

        modifications = state.get("modifications")
        by_chunk = state.get("by_chunk")
        if not isinstance(modifications, dict) or not isinstance(by_chunk, dict):
            return False
        current_record = modifications.get(voxel)
        if not (
            isinstance(current_record, (tuple, list))
            and len(current_record) == 2
        ):
            return False
        current = int(current_record[0])
        if current == replacement.block_id:
            return True
        if current != expected:
            return False
        yaw = (int(rotation) & 3) if replacement.yaw_rotatable else 0
        value = (replacement.block_id, yaw)
        chunk_edits = by_chunk.get(coord)
        if chunk_edits is None:
            chunk_edits = {}
        elif not isinstance(chunk_edits, dict):
            return False
        modifications[voxel] = value
        by_chunk[coord] = chunk_edits
        chunk_edits[voxel] = value
        if selected == self.dimension:
            self._world_revision += 1
            self._save_dirty = True
        return True

    def get_block_and_rotation_for_meshing(
        self, world_x: int, y: int, world_z: int
    ) -> tuple[int, int]:
        if y < 0:
            return (BEDROCK if GENERATE_BEDROCK and self.dimension != "end" else AIR), 0
        if y >= CHUNK_HEIGHT:
            return AIR, 0
        chunk_x = world_x // CHUNK_SIZE_X
        chunk_z = world_z // CHUNK_SIZE_Z
        coord = (chunk_x, chunk_z)
        chunk = self.chunks.get(coord)
        if chunk is None:
            return MISSING_BLOCK, 0
        local_x = world_x - chunk_x * CHUNK_SIZE_X
        local_z = world_z - chunk_z * CHUNK_SIZE_Z
        index = y + CHUNK_HEIGHT * local_z + _CHUNK_STRIDE_X * local_x
        return chunk.blocks[index], chunk.rotations[index] & 3

    def is_solid(
        self, world_x: float | int, y: float | int, world_z: float | int
    ) -> bool:
        voxel_x = math.floor(world_x)
        voxel_y = math.floor(y)
        voxel_z = math.floor(world_z)
        if voxel_y < 0:
            return self.dimension != "end"
        if voxel_y >= CHUNK_HEIGHT:
            return False
        chunk_x = voxel_x // CHUNK_SIZE_X
        chunk_z = voxel_z // CHUNK_SIZE_Z
        coord = (chunk_x, chunk_z)
        chunk = self.chunks.get(coord)
        if chunk is None:
            return MISSING_CHUNKS_ARE_SOLID_FOR_COLLISION
        local_x = voxel_x - chunk_x * CHUNK_SIZE_X
        local_z = voxel_z - chunk_z * CHUNK_SIZE_Z
        index = voxel_y + CHUNK_HEIGHT * local_z + _CHUNK_STRIDE_X * local_x
        return is_solid_block(chunk.blocks[index])

    def set_block(
        self,
        world_x: float | int,
        y: float | int,
        world_z: float | int,
        block_id: int,
        rotation: int = 0,
    ) -> bool:
        block = get_block_type(block_id)
        change_dimension = str(self.dimension)
        voxel_x = math.floor(world_x)
        voxel_y = math.floor(y)
        voxel_z = math.floor(world_z)
        if not 0 <= voxel_y < CHUNK_HEIGHT:
            return False

        chunk_x = voxel_x // CHUNK_SIZE_X
        chunk_z = voxel_z // CHUNK_SIZE_Z
        coord = (chunk_x, chunk_z)
        chunk = self.chunks.get(coord)
        if chunk is None:
            return False
        local_x = voxel_x - chunk_x * CHUNK_SIZE_X
        local_z = voxel_z - chunk_z * CHUNK_SIZE_Z
        index = voxel_y + CHUNK_HEIGHT * local_z + _CHUNK_STRIDE_X * local_x
        previous_block_id = int(chunk.blocks[index])
        geometry_changed = not (
            previous_block_id in (AIR, FIRE) and block.block_id in (AIR, FIRE)
        )
        yaw = (int(rotation) & 3) if block.yaw_rotatable else 0
        if not chunk.set_local(local_x, voxel_y, local_z, block.block_id, yaw):
            return False
        if previous_block_id in (WATER, LAVA):
            self._forget_fluid_cell(voxel_x, voxel_y, voxel_z, previous_block_id)

        key = (voxel_x, voxel_y, voxel_z)
        value = (block.block_id, yaw)
        self.modifications[key] = value
        self._modifications_by_chunk[coord][key] = value
        self._world_revision += 1
        self._save_dirty = True

        affected = (
            self._geometry_edit_chunk_coords(voxel_x, voxel_z)
            if geometry_changed else ()
        )

        for affected_coord in affected:
            affected_chunk = self.chunks.get(affected_coord)
            if affected_chunk is None:
                continue
            if affected_coord != coord:
                affected_chunk.revision += 1
            affected_chunk.dirty = True
            if affected_chunk.render_requested and self._can_mesh(affected_coord):
                self._request_mesh(affected_coord, priority=True)
        if geometry_changed:
            self._show_dirty_preview_for_edit(voxel_x, voxel_y, voxel_z)
        self._notify_block_simulations(key, previous_block_id, block.block_id)
        rebuilding_fluids = getattr(self, "_fluid_rebuild_active", False)
        if block.block_id == AIR and previous_block_id != AIR and not rebuilding_fluids:
            self._wake_adjacent_fluids(voxel_x, voxel_y, voxel_z)
        if (
            previous_block_id in (WATER, LAVA)
            and not getattr(self, "_fluid_contact_active", False)
            and not rebuilding_fluids
        ):
            # Removing or replacing a liquid cell changes the shortest paths
            # from every source.  Rebuild instead of leaving a permanent hole
            # or orphaned depth metadata around the edited cell.
            self._schedule_fluid_rebuild(previous_block_id)
        if (
            previous_block_id in (OBSIDIAN, NETHER_PORTAL)
            and block.block_id != previous_block_id
        ):
            self._collapse_invalid_portals_near(voxel_x, voxel_y, voxel_z)
        if (
            previous_block_id in RUNTIME_BLOCK_LIGHT_SPECS
            or block.block_id in RUNTIME_BLOCK_LIGHT_SPECS
        ):
            self._refresh_block_lights_near(
                (coord,),
                defer=previous_block_id == LAVA or block.block_id == LAVA,
            )
        callback = getattr(self, "_block_change_callback", None)
        if callable(callback):
            callback(change_dimension, key, previous_block_id, block.block_id)
        return True


    def set_blocks(
        self, edits: Iterable[tuple[int, int, int, int, int]], *, priority: bool = True
    ) -> int:
        """Apply edits, remeshing only geometry; simulation uses normal priority."""

        changed = 0
        change_dimension = str(self.dimension)
        notifications = []
        touched: set[ChunkCoord] = set()
        border_neighbors: set[ChunkCoord] = set()
        fluid_changes: list[tuple[int, int, int]] = []
        opened_cells: list[tuple[int, int, int]] = []
        invalidated_fluids: set[int] = set()
        portal_changes: list[tuple[int, int, int]] = []
        light_changed_chunks: set[ChunkCoord] = set()
        lava_light_changed = False
        for world_x, y, world_z, block_id, rotation in edits:
            block = get_block_type(block_id)
            vx, vy, vz = int(world_x), int(y), int(world_z)
            if not 0 <= vy < CHUNK_HEIGHT:
                continue
            cx, cz = vx // CHUNK_SIZE_X, vz // CHUNK_SIZE_Z
            coord = (cx, cz)
            chunk = self.chunks.get(coord)
            if chunk is None:
                continue
            lx, lz = vx - cx * CHUNK_SIZE_X, vz - cz * CHUNK_SIZE_Z
            index = vy + CHUNK_HEIGHT * lz + _CHUNK_STRIDE_X * lx
            previous_block_id = int(chunk.blocks[index])
            geometry_changed = not (
                previous_block_id in (AIR, FIRE) and block.block_id in (AIR, FIRE)
            )
            yaw = (int(rotation) & 3) if block.yaw_rotatable else 0
            if not chunk.set_local(lx, vy, lz, block.block_id, yaw):
                continue
            if (
                previous_block_id in RUNTIME_BLOCK_LIGHT_SPECS
                or block.block_id in RUNTIME_BLOCK_LIGHT_SPECS
            ):
                light_changed_chunks.add(coord)
                lava_light_changed = lava_light_changed or (
                    previous_block_id == LAVA or block.block_id == LAVA
                )
            if previous_block_id in (WATER, LAVA):
                self._forget_fluid_cell(vx, vy, vz, previous_block_id)
                invalidated_fluids.add(previous_block_id)
            if block.block_id == AIR and previous_block_id != AIR:
                opened_cells.append((vx, vy, vz))
            if (
                previous_block_id in (OBSIDIAN, NETHER_PORTAL)
                and block.block_id != previous_block_id
            ):
                portal_changes.append((vx, vy, vz))
            key = (vx, vy, vz)
            value = (block.block_id, yaw)
            self.modifications[key] = value
            self._modifications_by_chunk[coord][key] = value
            self._notify_block_simulations(key, previous_block_id, block.block_id)
            notifications.append((key, previous_block_id, block.block_id))
            changed += 1
            if not geometry_changed:
                continue
            touched.add(coord)
            border_neighbors.update(self._geometry_edit_chunk_coords(vx, vz) - {coord})
            if (previous_block_id in (WATER, LAVA)
                    or block.block_id in (WATER, LAVA)):
                fluid_changes.append((vx, vy, vz))

        if not changed:
            return 0
        self._world_revision += changed
        self._save_dirty = True
        for coord in touched | border_neighbors:
            chunk = self.chunks.get(coord)
            if chunk is None:
                continue
            if coord not in touched:
                chunk.revision += 1
                chunk.dirty = True
            if chunk.render_requested and self._can_mesh(coord):
                self._request_mesh(coord, priority=priority)
        if fluid_changes:
            self._show_dirty_preview_for_edits(fluid_changes)
        for vx, vy, vz in opened_cells:
            self._wake_adjacent_fluids(vx, vy, vz)
        if not getattr(self, "_fluid_rebuild_active", False):
            for fluid in sorted(invalidated_fluids):
                self._schedule_fluid_rebuild(fluid)
        for vx, vy, vz in portal_changes:
            self._collapse_invalid_portals_near(vx, vy, vz)
        if light_changed_chunks:
            self._refresh_block_lights_near(
                light_changed_chunks,
                defer=lava_light_changed,
            )
        callback = getattr(self, "_block_change_callback", None)
        if callable(callback):
            for key, previous, current in notifications:
                callback(change_dimension, key, previous, current)
        return changed

    def explode_blocks(
        self, center: tuple[float, float, float], radius: float
    ) -> int:
        """Destroy removable blocks in a spherical Creeper blast."""

        cx, cy, cz = map(float, center)
        r = max(0.5, float(radius))
        edits: list[tuple[int, int, int, int, int]] = []
        min_x, max_x = math.floor(cx - r), math.floor(cx + r)
        min_y, max_y = max(0, math.floor(cy - r)), min(CHUNK_HEIGHT - 1, math.floor(cy + r))
        min_z, max_z = math.floor(cz - r), math.floor(cz + r)
        r2 = r * r
        for x in range(min_x, max_x + 1):
            for y in range(min_y, max_y + 1):
                for z in range(min_z, max_z + 1):
                    dx, dy, dz = x + 0.5 - cx, y + 0.5 - cy, z + 0.5 - cz
                    distance2 = dx * dx + dy * dy + dz * dz
                    if distance2 > r2:
                        continue
                    block_id = self.get_block(x, y, z)
                    if block_id in (AIR, BEDROCK, OBSIDIAN, NETHER_PORTAL):
                        continue
                    block = get_block_type(block_id)
                    if not block.removable:
                        continue
                    # Ragged deterministic edge, solid core.
                    if distance2 > r2 * 0.64 and ((x * 31 + y * 17 + z * 13) & 3) == 0:
                        continue
                    edits.append((x, y, z, AIR, 0))
        return self.set_blocks(edits)

    @property
    def world_brightness(self) -> float:
        """Return the exact terrain multiplier used by live chunk shaders."""

        return self._world_brightness

    def set_world_brightness(self, value: float) -> None:
        """Apply a cheap global day/night multiplier to existing and future chunks."""

        self._world_brightness = max(0.18, min(1.15, float(value)))
        for renderer in self.renderers.values():
            renderer.set_world_brightness(self._world_brightness)

    # ------------------------------------------------------------------
    # Player/mob readiness and diagnostics
    # ------------------------------------------------------------------
    def active_end_object_visual_states(self) -> tuple[dict[str, object], ...]:
        """Discover native portal/crystal visuals once per changed chunk."""
        token = (str(self.dimension), int(self.dimension_revision))
        if getattr(self, "_end_object_visual_token", None) != token:
            self._end_object_visual_token = token
            self._end_object_visual_cache = {}
        cache = self._end_object_visual_cache
        for coord in tuple(cache):
            if coord not in self.chunks:
                del cache[coord]
        records: list[dict[str, object]] = []
        # End crystals share the local binary ID contract with the mesher.
        for coord, chunk in self.chunks.items():
            revision = int(chunk.revision)
            cached = cache.get(coord)
            if cached is None or cached[0] != revision:
                positions = []
                for block_id in (END_PORTAL, END_GATEWAY, END_CRYSTAL):
                    needle = bytes((block_id,))
                    offset = chunk.blocks.find(needle)
                    while offset != -1:
                        local_x, remainder = divmod(offset, _CHUNK_STRIDE_X)
                        local_z, y = divmod(remainder, CHUNK_HEIGHT)
                        positions.append({
                            "position": (coord[0] * CHUNK_SIZE_X + local_x, y,
                                         coord[1] * CHUNK_SIZE_Z + local_z),
                            "block_id": block_id,
                            "yaw": float(chunk.rotations[offset] & 3) * 90.0,
                        })
                        offset = chunk.blocks.find(needle, offset + 1)
                cached = (revision, tuple(positions))
                cache[coord] = cached
            records.extend(cached[1])
        if self.player is not None:
            player = tuple(map(float, self.player.position))
            records.sort(key=lambda record: sum(
                (float(record["position"][axis]) - player[axis]) ** 2 for axis in range(3)
            ))
        return tuple(records[:64])

    def spawn_position(self) -> tuple[float, float, float]:
        return self.dimension_spawn_position(self.dimension)

    def is_ready_for_player(self, world_x: float, world_z: float) -> bool:
        center = world_to_chunk(world_x, world_z)
        center_chunk = self.chunks.get(center)
        if center_chunk is None or not center_chunk.mesh_built:
            return False
        center_x, center_z = center
        return all(
            (center_x + dx, center_z + dz) in self.chunks
            for dx in (-1, 0, 1)
            for dz in (-1, 0, 1)
        )

    def find_surface_feet_y(
        self, world_x: float, world_z: float, start_y: int = CHUNK_HEIGHT - 1
    ) -> float | None:
        voxel_x = math.floor(world_x)
        voxel_z = math.floor(world_z)
        chunk_x = voxel_x // CHUNK_SIZE_X
        chunk_z = voxel_z // CHUNK_SIZE_Z
        coord = (chunk_x, chunk_z)
        chunk = self.chunks.get(coord)
        if chunk is None:
            return None
        local_x = voxel_x - chunk_x * CHUNK_SIZE_X
        local_z = voxel_z - chunk_z * CHUNK_SIZE_Z
        column = local_x * CHUNK_SIZE_Z + local_z
        column_start = local_x * _CHUNK_STRIDE_X + local_z * CHUNK_HEIGHT
        top = min(int(start_y), int(chunk.column_tops[column]) - 1)
        for y in range(top, -1, -1):
            block_id = chunk.blocks[column_start + y]
            if block_id != WATER and is_solid_block(block_id):
                return float(y + 1)
        return None

    def _start_autosave(self) -> None:
        """Write an immutable edit snapshot off the render thread."""

        thread = self._autosave_thread
        if thread is not None and thread.is_alive():
            return
        self._flush_falling_blocks()
        snapshot = dict(self.modifications)
        edit_path = Path(self.save_path)
        fluid_sources = set(self._fluid_sources[self.dimension])
        fluid_depths = dict(self._fluid_best_depth[self.dimension])
        fluid_path = Path(self.fluid_path)
        revision = self._world_revision
        progress_path = getattr(self, "end_progress_path", None)
        progress = getattr(self, "end_progress", None)
        progress_snapshot = None if progress is None else {
            "dragon_defeated": bool(progress.get("dragon_defeated", False)),
            "destroyed_crystals": list(progress.get("destroyed_crystals", [])),
            "defeated_shulkers": list(progress.get("defeated_shulkers", [])),
        }
        if progress_snapshot is not None and "credits_seen" in progress:
            progress_snapshot["credits_seen"] = bool(progress["credits_seen"])
        self._autosave_error = None
        self._autosave_elapsed = 0.0

        def worker() -> None:
            try:
                if progress_path is not None and progress_snapshot is not None:
                    save_end_progress(progress_path, progress_snapshot)
                save_edits(edit_path, snapshot)
                save_fluid_state(fluid_path, fluid_sources, fluid_depths)
            except BaseException as exc:  # Preserve the error for the main thread.
                self._autosave_error = exc
            else:
                self._last_saved_revision = max(self._last_saved_revision, revision)

        self._autosave_thread = threading.Thread(
            target=worker,
            name="voxel-autosave",
            daemon=True,
        )
        self._autosave_thread.start()

    def _poll_autosave(self) -> None:
        thread = self._autosave_thread
        if thread is None or thread.is_alive():
            return
        thread.join()
        self._autosave_thread = None
        if self._autosave_error is not None:
            print(f"Voxel autosave failed: {self._autosave_error}")
            self._autosave_error = None
            return
        if self._last_saved_revision >= self._world_revision:
            self._save_dirty = False
            self._end_progress_dirty = False

    def save_now(self) -> None:
        """Synchronously flush all edits, used by F5 and clean shutdown."""

        self._flush_falling_blocks()
        thread = self._autosave_thread
        if thread is not None:
            thread.join()
            self._autosave_thread = None
            if (
                self._autosave_error is None
                and self._last_saved_revision >= self._world_revision
            ):
                self._save_dirty = False
        progress_path = getattr(self, "end_progress_path", None)
        if progress_path is not None and (
            getattr(self, "_end_progress_dirty", False) or not Path(progress_path).exists()
        ):
            save_end_progress(progress_path, self.end_progress)
            self._end_progress_dirty = False
        if (
            not self._save_dirty
            and self.save_path.exists()
            and Path(self.fluid_path).exists()
        ):
            self._autosave_elapsed = 0.0
            return
        save_edits(self.save_path, dict(self.modifications))
        save_fluid_state(
            self.fluid_path,
            set(self._fluid_sources[self.dimension]),
            dict(self._fluid_best_depth[self.dimension]),
        )
        self._last_saved_revision = self._world_revision
        self._save_dirty = False
        self._autosave_error = None
        self._autosave_elapsed = 0.0

    def save_all_dimensions(self) -> None:
        """Synchronously persist every dimension and the End encounter state."""

        self.save_now()
        for name, state in self._dimension_states.items():
            if name == self.dimension:
                continue
            save_edits(state["save_path"], dict(state["modifications"]))
            save_fluid_state(
                state["fluid_path"],
                set(self._fluid_sources[name]),
                dict(self._fluid_best_depth[name]),
            )

    @property
    def lod_chunk_count(self) -> int:
        return sum(
            1 for coord, level in self._desired_lod.items()
            if level > 0 and coord in self.renderers
        )

    @property
    def loaded_chunk_count(self) -> int:
        return len(self.chunks)

    @property
    def visible_chunk_count(self) -> int:
        return sum(
            1
            for coord, chunk in self.chunks.items()
            if chunk.render_requested and coord in self.renderers and chunk.mesh_built
        )

    @property
    def visible_triangle_count(self) -> int:
        return sum(
            renderer.triangle_count
            for coord, renderer in self.renderers.items()
            if self.chunks.get(coord) is not None
            and self.chunks[coord].render_requested
        )

    @property
    def generation_queue_length(self) -> int:
        return len(self._generation_queue) + int(self._active_generation is not None)

    @property
    def mesh_queue_length(self) -> int:
        return (
            len(self._mesh_queued)
            + int(self._active_mesh is not None)
            + int(self._active_upload is not None)
        )
