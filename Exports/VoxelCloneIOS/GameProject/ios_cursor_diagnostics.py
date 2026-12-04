"""Finite cursor render probe, enabled only by ios_diagnostics.json.

Call update(ui) after the normal UI update.  A literal ``cursor_probe: true``
runs once per process when a modal first holds an item.  Four five-second
phases isolate baseline rendering, depth, fragment color and model geometry.
Importing this module neither reads configuration nor imports Ursina/Panda.
"""

from __future__ import annotations

import json
from pathlib import Path
from time import monotonic


_enabled: bool | None = None
_ran = False
_probe: dict | None = None
_PHASES = ("baseline", "normal_icon_depth", "constant_magenta", "visible_model_copy")
_PHASE_SECONDS = 5.0


def _opted_in() -> bool:
    global _enabled
    if _enabled is None:
        try:
            data = json.loads(Path(__file__).with_name("ios_diagnostics.json").read_text())
            _enabled = isinstance(data, dict) and data.get("cursor_probe") is True
        except (OSError, ValueError, TypeError):
            _enabled = False
    return _enabled


def _log(event: str, **values) -> None:
    print("[Voxel iOS cursor probe] " + json.dumps(
        {"event": event, **values}, separators=(",", ":"), default=str
    ), flush=True)


def _call(node, name: str, *args):
    try:
        method = getattr(node, name, None)
        return method(*args) if callable(method) else None
    except Exception as exc:
        return type(exc).__name__ + ": " + str(exc)


def _node_info(node, ui_root) -> dict | None:
    if node is None:
        return None
    matches = _call(node, "find_all_matches", "**/+GeomNode")
    try:
        geom_count = matches.get_num_paths() if hasattr(matches, "get_num_paths") else len(matches)
    except (AttributeError, TypeError):
        geom_count = None
    return {
        "name": str(getattr(node, "name", "")),
        "enabled": getattr(node, "enabled", None),
        "hidden": _call(node, "is_hidden"),
        "stashed": _call(node, "is_stashed"),
        "net_state": str(_call(node, "get_net_state")),
        "transform_camera_ui": str(_call(node, "get_transform", ui_root)),
        "bounds": str(_call(node, "get_bounds")),
        "geom_nodes": geom_count,
    }


def _reference(ui):
    cursor = ui.cursor_widget.icon
    for widget in getattr(ui, "inventory_widgets", ()):
        icon = widget.icon
        model = getattr(icon, "model", None)
        if (icon is not cursor and getattr(icon, "enabled", False) and model is not None
                and not _call(icon, "is_hidden") and not _call(icon, "is_stashed")):
            return icon
    return None


def _snapshot_phase(state: dict, **extra) -> None:
    icon = state["icon"]
    reference = _reference(state["ui"])
    _log(_PHASES[state["phase"]],
         icon=_node_info(icon, state["ui_root"]),
         model=_node_info(getattr(icon, "model", None), state["ui_root"]),
         reference_icon=_node_info(reference, state["ui_root"]),
         reference_model=_node_info(getattr(reference, "model", None), state["ui_root"]),
         shader=getattr(getattr(icon, "shader", None), "name", None), **extra)


def _material(icon) -> tuple:
    return (icon.color, icon.texture, icon.texture_scale, icon.texture_offset)


def _apply_material(icon, material: tuple) -> None:
    icon.color, icon.texture = material[:2]
    icon.texture_scale, icon.texture_offset = material[2:]


def _original_shader(state: dict) -> None:
    icon = state["icon"]
    material = _material(icon)
    icon.shader = state["shader"]
    # Shader assignment reapplies default UV inputs. Keep the current stack's
    # material even if the user exchanged the carried item during the probe.
    _apply_material(icon, material)


def _magenta_shader(state: dict):
    from ursina import Shader

    source = state["shader"]
    vertex = getattr(source, "vertex", None)
    if not vertex:
        raise RuntimeError("Cursor shader has no vertex source to preserve")
    return Shader(
        name="ios_cursor_probe_constant_magenta", language=Shader.GLSL,
        vertex=vertex,
        fragment="#version 120\nvoid main() { gl_FragColor = vec4(1.0, 0.0, 1.0, 1.0); }\n",
        default_input=dict(getattr(source, "default_input", {})),
    )


def _copy_reference_model(state: dict) -> bool:
    reference = _reference(state["ui"])
    if reference is None:
        return False
    icon = state["icon"]
    material = _material(icon)
    # NodePath.copy_to makes an independent subtree. Do not use Entity.model's
    # setter: it removes the old node, which must survive for exact restoration.
    copied = reference.model.copy_to(icon)
    state["copied_model"] = copied
    copied.set_transform(state["model_transform"])
    copied.set_state(state["model_state"])
    state["model"].detach_node()
    icon._model = copied
    _apply_material(icon, material)
    return True


def _restore(state: dict, reason: str) -> None:
    global _probe
    icon = state["icon"]
    errors = []
    material = None
    xy = None
    try:
        material = _material(icon)
        xy = (icon.x, icon.y)
    except Exception as exc:
        errors.append("read_live_state: " + repr(exc))
    # Attempt each part independently so an unavailable shader or texture cannot
    # strand the detached original model or the diagnostic depth.
    for label, action in (
        ("original_model", lambda: _restore_model(state)),
        ("transform", lambda: icon.set_transform(state["transform"])),
        ("shader", lambda: setattr(icon, "shader", state["shader"])),
    ):
        try:
            action()
        except Exception as exc:
            errors.append(label + ": " + repr(exc))
    if xy is not None:
        try:
            icon.x, icon.y = xy
        except Exception as exc:
            errors.append("live_pointer: " + repr(exc))
    if material is not None:
        try:
            _apply_material(icon, material)
        except Exception as exc:
            errors.append("live_material: " + repr(exc))
    _probe = None
    _log("restored", reason=reason, errors=errors,
         model=_node_info(getattr(icon, "model", None), state["ui_root"]))


def _restore_model(state: dict) -> None:
    original = state["model"]
    # Reattach first, before removing a copy; even a cleanup failure leaves the
    # real model attached and selected by the UI painter.
    original.reparent_to(state["icon"])
    state["icon"]._model = original
    original.set_transform(state["model_transform"])
    original.set_state(state["model_state"])
    copied = state.get("copied_model")
    if copied is not None:
        copied.remove_node()
        state["copied_model"] = None


def update(ui) -> None:
    """Advance the opt-in probe; always leave ordinary UI pointer XY intact."""
    global _probe, _ran
    if not _opted_in() or (_ran and _probe is None):
        return
    state = _probe
    try:
        modal_open = bool(ui is not None and
                          (getattr(ui, "inventory_open", False) or getattr(ui, "trade_open", False)))
        carrying = ui is not None and getattr(ui, "cursor_stack", None) is not None
        if state is not None and (state["ui"] is not ui or not modal_open or not carrying):
            _restore(state, "ui_changed" if state["ui"] is not ui else
                     "modal_closed" if not modal_open else "cursor_dropped")
            return
        if not modal_open or not carrying:
            return
        now = monotonic()
        if state is None:
            _ran = True
            from ursina import camera

            icon = ui.cursor_widget.icon
            model = icon.model
            if model is None:
                raise RuntimeError("Cursor icon has no model to snapshot")
            state = {
                "ui": ui, "ui_root": camera.ui, "icon": icon, "model": model,
                "shader": icon.shader, "transform": icon.get_transform(), "z": icon.z,
                "model_transform": model.get_transform(), "model_state": model.get_state(),
                "phase": 0, "phase_started": now, "copied_model": None,
            }
            _probe = state
            _snapshot_phase(state)
            return
        if now - state["phase_started"] < _PHASE_SECONDS:
            return
        state["phase"] += 1
        state["phase_started"] = now
        if state["phase"] >= len(_PHASES):
            _restore(state, "completed")
            return
        icon = state["icon"]
        icon.z = state["z"]
        _original_shader(state)
        if state["phase"] == 1:
            icon.z = 0.06
        elif state["phase"] == 2:
            material = _material(icon)
            icon.shader = _magenta_shader(state)
            _apply_material(icon, material)
        elif state["phase"] == 3:
            copied = _copy_reference_model(state)
            _snapshot_phase(state, model_copy_applied=copied)
            return
        _snapshot_phase(state)
    except Exception as exc:
        _ran = True
        _log("error", error=repr(exc))
        if state is not None:
            _restore(state, "error")
