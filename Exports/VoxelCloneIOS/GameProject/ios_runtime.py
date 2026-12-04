"""Small platform boundary for the unchanged world, combat, and inventory code.

The host transports touch state and save snapshots through two MEMFS JSON files.
All gameplay input still enters Ursina's normal input dispatcher.
"""

from __future__ import annotations

import base64
import functools
import json
import math
import os
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parent
INPUT_PATH = ROOT / "__voxel_mobile_input.json"
SAVE_SNAPSHOT_PATH = ROOT / "__voxel_mobile_saves.json"
SAVE_SUFFIXES = {".vxe", ".vxf", ".vxs", ".vxp"}
_installed = False
_save_dirty = True
_save_revision = 0
_last_save_publish = 0.0
_retained_runtime = None
_bridge = None


def is_mobile() -> bool:
    return sys.platform == "emscripten" or os.environ.get("VOXEL_IOS") == "1"


def elytra_test_enabled() -> bool:
    return os.environ.get("VOXEL_ELYTRA_TEST") == "1"


def uses_external_frame_pump() -> bool:
    """The bundled C++ WebAssembly host owns stepping and browser yielding."""
    return sys.platform == "emscripten"


def _mark_save(function):
    @functools.wraps(function)
    def wrapped(*args, **kwargs):
        global _save_dirty
        result = function(*args, **kwargs)
        _save_dirty = True
        return result
    return wrapped


def publish_saves(*, force: bool = False) -> None:
    """Expose the complete coherent save set for native atomic persistence."""
    global _save_dirty, _save_revision, _last_save_publish
    if elytra_test_enabled():
        return
    now = monotonic()
    if not force and (not _save_dirty or now - _last_save_publish < 1.0):
        return
    files = [
        {"path": path.name, "data": base64.b64encode(path.read_bytes()).decode("ascii")}
        for path in sorted(ROOT.iterdir())
        if path.is_file() and path.suffix in SAVE_SUFFIXES
    ]
    _save_revision += 1
    temporary = SAVE_SNAPSHOT_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"version": 1, "revision": _save_revision,
                                     "files": files}, separators=(",", ":")),
                         encoding="utf-8")
    temporary.replace(SAVE_SNAPSHOT_PATH)
    _save_dirty = False
    _last_save_publish = now
    if sys.platform == "emscripten":
        import emscripten
        # Notify in the saving frame, before WebKit can be suspended. Read the
        # already-written JSON in JS rather than copying it into a script literal.
        emscripten.run_script_string(
            "window.voxelIOSSaveFiles && window.voxelIOSSaveFiles("
            "(typeof FS !== 'undefined' ? FS : (Module.FS || window.FS)).readFile("
            + json.dumps(str(SAVE_SNAPSHOT_PATH))
            + ",{encoding:'utf8'}))")


def _restore_native_saves() -> None:
    # A fresh WKWebView receives the latest persisted save array before loading
    # the runtime. Project archives remain immutable; restored saves win.
    if sys.platform != "emscripten" or elytra_test_enabled():
        return
    import emscripten

    raw = emscripten.run_script_string(
        "JSON.stringify(window.__voxelNativeSavedFiles || [])")
    records = json.loads(raw or "[]")
    if not isinstance(records, list) or len(records) > 32:
        raise ValueError("invalid native voxel save snapshot")
    for record in records:
        name = record.get("path", "")
        if (not isinstance(name, str) or Path(name).name != name
                or Path(name).suffix not in SAVE_SUFFIXES):
            raise ValueError("invalid native voxel save path")
        data = base64.b64decode(record["data"], validate=True)
        if len(data) > 16 * 1024 * 1024:
            raise ValueError("native voxel save exceeds its limit")
        (ROOT / name).write_bytes(data)


def install() -> None:
    global _installed
    if _installed or not is_mobile():
        return
    _installed = True
    _restore_native_saves()

    import ios_hashlib
    ios_hashlib.install()

    import settings

    # Keep WORLD_SEED, NOISE_OCTAVES, mobs, structures, dimensions and every
    # simulation rule identical. These values affect resource scheduling only.
    settings.UNLOAD_DISTANCE = max(4, settings.RENDER_DISTANCE + settings.DATA_BORDER + 1)
    settings.GENERATION_TIME_BUDGET = 0.00125
    settings.MESH_TIME_BUDGET = 0.00125
    settings.EDIT_MESH_TIME_BUDGET = 0.0025
    settings.FINAL_MESH_QUADS_PER_UPLOAD = 512
    settings.MAX_MESH_STEPS_PER_FRAME = 96
    settings.WINDOW_SIZE = (960, 540)
    settings.SHOW_DEBUG_TEXT = False

    if sys.platform == "emscripten":
        # MEMFS has no disk to fsync; final writes are atomically replaced and
        # then acknowledged/persisted by the Swift host.
        os.fsync = lambda _fd: None

    import savegame
    import end_progress

    for module in (savegame, end_progress):
        for name in tuple(vars(module)):
            if name.startswith("save_") and callable(getattr(module, name)):
                setattr(module, name, _mark_save(getattr(module, name)))

    import mouse_capture
    mouse_capture.MouseCapture = MobileMouseCapture

    import ios_shaders
    ios_shaders.install()

    # Main-thread writes use the exact same serializers; CPython's WASM build
    # cannot start the desktop autosave worker thread.
    import world
    world.VoxelWorld._start_autosave = lambda self: self.save_now()
    original_world_update = world.VoxelWorld.update

    @functools.wraps(original_world_update)
    def observed_world_update(self):
        self._ios_diagnostic_updates = getattr(self, "_ios_diagnostic_updates", 0) + 1
        started = monotonic()
        try:
            return original_world_update(self)
        finally:
            self._ios_diagnostic_update_ms = (monotonic() - started) * 1000.0

    world.VoxelWorld.update = observed_world_update


class MobileMouseCapture:
    """Logical capture for touch; leave native pointer warping to desktop code."""

    def __init__(self, mouse, window_provider):
        self.mouse = mouse
        # PlayerController also consults this callback directly before zooming.
        self.window_provider = window_provider
        self.requested = False

    def set_locked(self, locked: bool) -> None:
        self.requested = bool(locked)
        for name, value in (("locked", self.requested), ("visible", not self.requested)):
            if isinstance(getattr(type(self.mouse), name, None), property):
                setattr(self.mouse, "_" + name, value)
            else:
                setattr(self.mouse, name, value)
        # Ursina's normal unlocked mouse still supplies menu hover and clicks.
        self.mouse.enabled = not self.requested
        self.mouse.velocity = (0.0, 0.0, 0.0)
        self.mouse.moving = False

    def ready(self, dt: float) -> bool:
        return self.requested


def _finite(value, default=0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def initialize_app(app) -> None:
    global _bridge
    if not is_mobile():
        return
    # Frozen Ursina owns a separate manager, while ShowBase's audioLoop pumps
    # only its registered managers. Register it before GameAudio creates a
    # streaming song so OpenAL can keep refilling its decoded buffer queue.
    try:
        import importlib
        from panda3d.core import ConfigVariableString
        manager = importlib.import_module("ursina.audio")._audio_manager
        registered = manager == getattr(app, "musicManager", None) or manager in getattr(app, "sfxManagerList", ())
        if not registered:
            app.addSfxManager(manager)
        print("[Voxel iOS audio] " + json.dumps({
            "manager": manager.get_type().get_name(),
            "valid": bool(manager.is_valid()),
            "active": bool(manager.get_active()),
            "volume": float(manager.get_volume()),
            "library": ConfigVariableString("audio-library-name").value,
            "registered": manager in getattr(app, "sfxManagerList", ()) or manager == getattr(app, "musicManager", None),
        }, separators=(",", ":")), flush=True)
    except Exception as error:
        print("[Voxel iOS audio] " + json.dumps({"error": str(error)}, separators=(",", ":")), flush=True)
    import ios_shaders
    ios_shaders.apply_root_defaults()
    from ursina import Entity, Vec3, application, held_keys, mouse, time
    import ios_render_diagnostics
    ios_render_diagnostics.initialize(app)

    class InputBridge(Entity):
        def __init__(self):
            super().__init__(name="ios_input_bridge", model=None,
                             ignore_paused=True, ignore_input=True)
            self._sequence = -1
            self._action_id = -1
            self._look = (0.0, 0.0)
            self._owned_keys = set()
            self._state = None
            self._first_update = True
            self._diagnostic_started = monotonic()
            self._diagnostic_next = 0.0
            self._diagnostic_frames = 0
            self._pointer_state = None
            self._pointer_diagnostics = 0
            self._look_diagnostics = 0
            self._previous_look = None
            self._cursor_diagnostic_pending = False
            self.ui = None
            self.player = None
            self.interaction = None
            self.world = None

        def update(self):
            self._diagnostic_frames += 1
            if self._cursor_diagnostic_pending:
                self._cursor_diagnostic_pending = False
                self._diagnostic_cursor("next_frame")
            if self._previous_look is not None and self.player is not None:
                before = self._previous_look
                print("[Voxel iOS look result] " + json.dumps({
                    "before": before, "after": [float(self.player.rotation_y), float(self.player.pitch)],
                    "velocity": list(mouse.velocity)}, separators=(",", ":")), flush=True)
                self._previous_look = None
            if self._first_update:
                self._first_update = False
                print("[Voxel iOS] First game frame", flush=True)
            if bool(mouse.locked):
                mouse.velocity = Vec3(0, 0, 0)
                mouse.moving = False
            if INPUT_PATH.is_file():
                try:
                    self._read_input(json.loads(INPUT_PATH.read_text(encoding="utf-8")))
                except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
                    pass
            self._update_ui_state()
            publish_saves()
            self._diagnostic_streaming()
            ios_render_diagnostics.update(self.world, self.player)

        def _diagnostic_streaming(self):
            elapsed = monotonic() - self._diagnostic_started
            if elapsed < self._diagnostic_next:
                return
            interval = 0.5 if elytra_test_enabled() else (1.0 if elapsed < 10.0 else 10.0)
            self._diagnostic_next = elapsed + interval
            world = self.world
            if world is None:
                print("[Voxel iOS stream] no world binding", flush=True)
                return
            from ursina import scene
            import settings
            chunks = world.chunks
            renderers = world.renderers

            def job_line(job):
                frame = getattr(job, "gi_frame", None)
                return getattr(frame, "f_lineno", None)

            player = self.player
            payload = {
                "seconds": round(elapsed, 2), "frames": self._diagnostic_frames,
                "dt": round(float(time.dt), 5), "paused": bool(application.paused),
                "world_updates": getattr(world, "_ios_diagnostic_updates", 0),
                "world_update_ms": round(getattr(world, "_ios_diagnostic_update_ms", 0.0), 2),
                "world_enabled": bool(world.enabled), "world_ignore": bool(world.ignore),
                "dimension": str(world.dimension),
                "player": None if player is None else [round(float(v), 2) for v in (player.x, player.y, player.z)],
                "ready": bool(player is not None and player.movement_ready),
                "chunks": len(chunks), "desired": len(world._desired_data),
                "renderers": len(renderers), "built": sum(bool(chunk.mesh_built) for chunk in chunks.values()),
                "render_entities": sum(len(renderer.entities) for renderer in renderers.values()),
                "triangles": sum(int(renderer.triangle_count) for renderer in renderers.values()),
                "generation_queue": world.generation_queue_length,
                "generation_active": world._active_generation_coord,
                "generation_line": job_line(world._active_generation),
                "mesh_queue": world.mesh_queue_length,
                "mesh_active": world._active_mesh_coord,
                "mesh_line": job_line(world._active_mesh),
                "upload_active": world._active_upload_coord,
                "upload_line": job_line(world._active_upload),
                "entities": len(scene.entities),
                "generation_budget_ms": settings.GENERATION_TIME_BUDGET * 1000,
                "mesh_budget_ms": settings.MESH_TIME_BUDGET * 1000,
            }
            if elytra_test_enabled() and player is not None and self.interaction is not None:
                chest = self.interaction.inventory.equipment_slot("chest")
                payload.update(
                    gliding=player.is_gliding,
                    chest=chest.item if chest is not None else None,
                    yaw=round(float(player.rotation_y), 2),
                    pitch=round(float(player.pitch), 2),
                    vertical_velocity=round(float(player.vertical_velocity), 3),
                    grounded=bool(player.grounded),
                )
            print("[Voxel iOS stream] " + json.dumps(payload, separators=(",", ":")), flush=True)

        def _read_input(self, state):
            if not isinstance(state, dict) or state.get("version") != 1:
                return
            sequence = int(state.get("sequence", -1))
            if sequence <= self._sequence:
                return
            self._sequence = sequence
            look = (_finite(state.get("lookX")), _finite(state.get("lookY")))
            dx, dy = look[0] - self._look[0], look[1] - self._look[1]
            self._look = look
            if bool(mouse.locked):
                height = max(1, app.win.get_y_size())
                mouse.velocity = Vec3(dx / height, -dy / height, 0)
                mouse.moving = bool(dx or dy)
                if (dx or dy) and self._look_diagnostics < 16:
                    self._look_diagnostics += 1
                    before = None if self.player is None else [float(self.player.rotation_y), float(self.player.pitch)]
                    self._previous_look = before
                    print("[Voxel iOS look input] " + json.dumps({
                        "sequence": sequence, "pixels": [dx, dy], "velocity": list(mouse.velocity),
                        "locked": bool(mouse.locked), "before": before}, separators=(",", ":")), flush=True)
            self._apply_pointer(state.get("pointer"))
            held = state.get("held", [])
            desired = {key: 1.0 for key in held[:64] if isinstance(key, str)}
            x = max(-1.0, min(1.0, _finite(state.get("moveX"))))
            y = max(-1.0, min(1.0, _finite(state.get("moveY"))))
            for key, value in (("a", -x), ("d", x), ("s", -y), ("w", y)):
                if value > 0:
                    # A partial joystick tilt must not weaken a hardware key.
                    desired[key] = max(desired.get(key, 0.0), value)
            for key in self._owned_keys - desired.keys():
                held_keys[key] = 0
            for key, value in desired.items():
                held_keys[key] = value
            self._owned_keys = set(desired)
            for action in state.get("actions", [])[-128:]:
                action_id = int(action.get("id", -1))
                if action_id <= self._action_id:
                    continue
                self._action_id = action_id
                key = action.get("key")
                if key == "__voxel_save__":
                    self.save_now()
                elif key == "__voxel_shutdown__":
                    shutdown()
                elif isinstance(key, str) and len(key) <= 48:
                    self._apply_pointer(action.get("pointer"))
                    app.input(key, is_raw=True)
                    if "mouse" in key:
                        self._diagnostic_pointer(key)

        def _apply_pointer(self, pointer):
            if not isinstance(pointer, dict) or self.ui is None:
                return
            setter = getattr(self.ui, "set_mobile_pointer", None)
            if not callable(setter):
                return
            active = bool(pointer.get("active", False))
            x = max(0.0, min(1.0, _finite(pointer.get("x"))))
            y = max(0.0, min(1.0, _finite(pointer.get("y"))))
            self._pointer_state = {"x": x, "y": y, "active": active}
            setter(x, y, active=active)

        def _diagnostic_pointer(self, key):
            if self._pointer_diagnostics >= 24:
                return
            self._pointer_diagnostics += 1
            watcher = getattr(app, "mouseWatcherNode", None)
            hovered = getattr(mouse, "hovered_entity", None)
            ui = self.ui
            target = None
            try:
                getter = getattr(ui, "_slot_target_for_pointer", None)
                target = str(getter()) if callable(getter) else None
            except Exception as exc:
                target = type(exc).__name__
            print("[Voxel iOS pointer] " + json.dumps({
                "key": key, "pointer": self._pointer_state,
                "mouse": list(mouse.position), "in_window": bool(getattr(mouse, "in_window", False)),
                "has_mouse": bool(watcher is not None and watcher.has_mouse()),
                "hover": getattr(hovered, "name", None), "target": target,
                "cursor": str(getattr(ui, "cursor_stack", None)),
                "inventory": bool(ui is not None and ui.inventory_open),
            }, separators=(",", ":")), flush=True)
            self._diagnostic_cursor("after_" + key)
            self._cursor_diagnostic_pending = True

        def _diagnostic_cursor(self, label):
            ui = self.ui
            widget = getattr(ui, "cursor_widget", None)
            if widget is None:
                return

            def node_info(node):
                if node is None:
                    return None
                result = {"name": getattr(node, "name", None)}
                for name in ("enabled", "position", "world_position", "scale", "world_scale", "color"):
                    try:
                        value = getattr(node, name, None)
                        result[name] = list(value) if name != "enabled" and value is not None else value
                    except Exception as exc:
                        result[name] = type(exc).__name__
                for name in ("is_hidden", "is_stashed", "has_disabled_ancestor", "get_color_scale"):
                    try:
                        method = getattr(node, name, None)
                        value = method() if callable(method) else None
                        result[name] = list(value) if name == "get_color_scale" and value is not None else value
                    except Exception as exc:
                        result[name] = type(exc).__name__
                result["state"] = str(node.get_state())
                return result

            icon = widget.icon
            texture = getattr(icon, "texture", None)
            panda_texture = getattr(texture, "_texture", texture)
            texture_info = None
            if texture is not None:
                texture_info = {"name": str(getattr(texture, "name", "")),
                                "path": str(getattr(texture, "path", ""))}
                try:
                    texture_info["size"] = [panda_texture.get_x_size(), panda_texture.get_y_size()]
                except Exception as exc:
                    texture_info["size"] = type(exc).__name__
            shader = getattr(icon, "shader", None)
            print("[Voxel iOS cursor] " + json.dumps({
                "event": label, "stack": str(getattr(ui, "cursor_stack", None)),
                "mobile_pointer": getattr(ui, "_mobile_pointer", None),
                "pointer_position": list(ui._pointer_position()),
                "icon": node_info(icon), "model": node_info(getattr(icon, "model", None)),
                "parent": node_info(getattr(icon, "parent", None)),
                "frame": node_info(widget.frame), "fallback": node_info(widget.fallback_text),
                "texture": texture_info, "shader": getattr(shader, "name", str(shader)),
            }, separators=(",", ":")), flush=True)

        def save_now(self):
            if self.world is not None:
                self.world.save_all_dimensions()
            if self.interaction is not None:
                self.interaction.save_state()
            publish_saves(force=True)

        def _update_ui_state(self):
            inventory = bool(self.ui is not None and
                             (self.ui.inventory_open or self.ui.trade_open))
            paused = bool(application.paused or not mouse.locked)
            model = getattr(self.interaction, "inventory", None)
            if model is None:
                model = getattr(self.ui, "_inventory_model", None)
            selected = max(1, min(9, int(getattr(model, "selected_hotbar_slot", 0)) + 1))
            state = (inventory, paused, selected)
            if state == self._state:
                return
            self._state = state
            if sys.platform == "emscripten":
                import emscripten
                payload = json.dumps({"inventoryOpen": inventory, "paused": paused,
                                      "selectedSlot": str(selected)})
                emscripten.run_script_string(
                    "window.voxelIOSSetUIState && window.voxelIOSSetUIState(" + payload + ")")

    _bridge = InputBridge()


def bind_runtime(objects) -> None:
    """Bind input, UI and checkpoint owners before Panda steps its first frame."""
    if _bridge is not None:
        # Stable named bindings avoid depending on the tuple's relative order.
        for obj in objects:
            name = type(obj).__name__
            if name == "VoxelWorld":
                _bridge.world = obj
            elif name == "VoxelPlayer":
                _bridge.player = obj
            elif name == "GameUI":
                _bridge.ui = obj
            elif name == "VoxelInteraction":
                _bridge.interaction = obj
        from loot import RECIPES_BY_KEY
        from world_objects import resolve_bed_interaction

        print("[Voxel iOS gameplay] " + json.dumps({
            "build": 9,
            "keyboard_controls": "wasd",
            "boat_model": "textured_oak",
            "boat_hits_to_break": 3,
            "boat_land_placement": True,
            "boat_lava_lifetime_seconds": 2.0,
            "boat_mob_passenger": "rear",
            "boat_player_seat": "front",
            "boats": type(getattr(_bridge.interaction, "boats", None)).__name__,
            "powder_per_rod": RECIPES_BY_KEY["blaze_powder"].output.count,
            "nether_bed_action": resolve_bed_interaction(
                is_night=False, shift_held=False, dimension="nether",
            ).action.value,
        }, separators=(",", ":")), flush=True)
        try:
            cursor_probe = bool(json.loads((ROOT / "ios_diagnostics.json").read_text()).get("cursor_probe"))
        except (OSError, ValueError, TypeError):
            cursor_probe = False
        if cursor_probe:
            import ios_cursor_diagnostics
            from ursina import Entity
            # Created after GameUI and every gameplay owner, so the temporary
            # visual probe runs after the UI's ordinary per-frame painter.
            _bridge._cursor_probe_entity = Entity(
                name="ios_cursor_probe_bridge", model=None,
                ignore_paused=True, ignore_input=True,
                update=lambda: ios_cursor_diagnostics.update(_bridge.ui))
    publish_saves(force=True)


def retain_runtime(objects, cleanup) -> None:
    global _retained_runtime
    _retained_runtime = (objects, cleanup)


def shutdown() -> None:
    global _retained_runtime
    retained, _retained_runtime = _retained_runtime, None
    if retained is not None:
        retained[1]()
        publish_saves(force=True)
