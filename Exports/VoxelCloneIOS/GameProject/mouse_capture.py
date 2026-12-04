"""Native mouse capture without cursor warps or stale window-property requests.

Ursina's locked mouse uses absolute coordinates and warps the OS cursor.  On
macOS that warp also cancels native relative capture.  Disable Ursina's mouse
sampling during gameplay and read Panda's accumulated relative motion instead;
menus retain normal Ursina pointer input.  Cursor requests must be fresh so
locking never reapplies a previous window position or size.
"""

from __future__ import annotations

import math
from typing import Callable


class MouseCapture:
    def __init__(self, mouse: object, window_provider: Callable[[], object]) -> None:
        self.mouse = mouse
        self.window_provider = window_provider
        self.requested = False
        self._phase = "idle"
        self._previous = None
        self._size = None
        self._target_mode = None
        self._relative = True
        self._wait_frames = 0
        self._request_frames = 0
        self._saved_enabled = None

    def _window(self):
        window = self.window_provider()
        if window is None or not hasattr(window, "get_properties"):
            return None
        return window

    def _clear_motion(self) -> None:
        self.mouse.velocity = (0.0, 0.0, 0.0)
        self.mouse.moving = False
        self.mouse._locked_mouse_last_frame = True
        self._previous = None

    def _logical_state(self, locked: bool, visible: bool) -> None:
        # Do not invoke Ursina's setters: both submit the entire global
        # WindowProperties, including a stale window origin and size.
        for name, value in (("locked", locked), ("visible", visible)):
            if isinstance(getattr(type(self.mouse), name, None), property):
                setattr(self.mouse, "_" + name, value)
            else:  # Graphics-free test hosts use plain attributes.
                setattr(self.mouse, name, value)

    def _native_request(self, window, mode, hidden: bool) -> None:
        request = type(window.get_properties())()
        request.set_mouse_mode(mode)
        request.set_cursor_hidden(hidden)
        window.request_properties(request)

    def _resume_ursina(self) -> None:
        if self._saved_enabled is not None:
            self.mouse.enabled = self._saved_enabled
            self._saved_enabled = None

    def _capture(self, window) -> None:
        if self._saved_enabled is None:
            self._saved_enabled = getattr(self.mouse, "enabled", True)
        # mouse.update() must never warp while Panda is in relative mode.
        self.mouse.enabled = False
        self._logical_state(True, False)
        self._clear_motion()
        self._target_mode = window.get_properties().M_relative
        self._relative = True
        self._request_frames = 0
        # Cocoa accepts relative events only while the physical cursor is
        # inside the content view.  Recover an outside pointer before turning
        # relative mode on; a warp during relative mode would cancel it.
        if not window.get_pointer(0).get_in_window():
            self._phase = "prepare"
            if window.get_properties().get_mouse_mode() == self._target_mode:
                self._native_request(window, window.get_properties().M_absolute, True)
            return
        self._phase = "requesting"
        self._native_request(window, self._target_mode, True)

    def set_locked(self, locked: bool) -> None:
        value = bool(locked)
        if value == self.requested:
            return
        self.requested = value
        self._clear_motion()
        window = self._window()
        if not value:
            self._phase = "idle"
            self._logical_state(False, True)
            self._resume_ursina()
            if window is not None:
                self._native_request(window, window.get_properties().M_absolute, False)
        elif window is None:
            self._phase = "idle"
            self._logical_state(True, False)
        else:
            self._capture(window)

    def _baseline(self, window) -> bool:
        width, height = window.get_x_size(), window.get_y_size()
        self._size = (width, height)
        if width <= 0 or height <= 0:
            self._previous = None
            return False
        if not self._relative:
            # Fallback for desktops without native relative capture.  Only
            # this code owns centering, and it never toggles the lock on a
            # failed warp.  Wait for a usable pointer without moving the view.
            center = (round(width / 2), round(height / 2))
            if not window.move_pointer(0, *center):
                self._previous = None
                return False
            self._previous = center
        else:
            pointer = window.get_pointer(0)
            self._previous = (pointer.get_x(), pointer.get_y())
        return True

    def ready(self, dt: float) -> bool:
        """Sample relative input, dropping coordinate changes during capture."""
        if not self.requested:
            return False
        window = self._window()
        if window is None:
            return bool(self.mouse.locked)
        # Ursina may have cleared velocity earlier this frame.  Its value is
        # never a camera input in the native path, including during relocking.
        self.mouse.velocity = (0.0, 0.0, 0.0)
        self.mouse.moving = False
        properties = window.get_properties()
        if not properties.get_foreground() or properties.get_minimized():
            if self._phase != "unfocused":
                self._logical_state(False, True)
                self._clear_motion()
                self._resume_ursina()
                self._native_request(window, properties.M_absolute, False)
                self._phase = "unfocused"
            return False
        if self._phase == "unfocused":
            self._capture(window)
            return False
        if self._phase == "prepare":
            if properties.get_mouse_mode() == properties.M_relative:
                return False
            if not window.get_pointer(0).get_in_window():
                width, height = window.get_x_size(), window.get_y_size()
                if width <= 0 or height <= 0:
                    return False
                if not window.move_pointer(0, round(width / 2), round(height / 2)):
                    return False
                if not window.get_pointer(0).get_in_window():
                    return False
            self._capture(window)
            return False
        if self._phase == "requesting":
            if properties.get_mouse_mode() != self._target_mode:
                self._request_frames += 1
                if self._request_frames < 3:
                    return False
                if self._relative:
                    self._relative = False
                    self._target_mode = properties.M_confined
                    self._request_frames = 0
                    self._native_request(window, self._target_mode, True)
                    return False
                # Confined can also be unsupported.  Absolute input with one
                # centering owner is still usable; do not enter a retry loop.
                self._target_mode = properties.get_mouse_mode()
            self._phase = "settling"
            self._wait_frames = 2
            self._baseline(window)
            return False
        size = (window.get_x_size(), window.get_y_size())
        if properties.get_mouse_mode() != self._target_mode:
            self._capture(window)
            return False
        if self._phase == "settling" or size != self._size or self._previous is None:
            if self._baseline(window):
                self._wait_frames = max(0, self._wait_frames - 1)
                if self._wait_frames == 0:
                    self._phase = "active"
            return False

        pointer = window.get_pointer(0)
        position = (pointer.get_x(), pointer.get_y())
        if not self._relative and not pointer.get_in_window():
            self._previous = None
            return False
        dx = position[0] - self._previous[0]
        dy = position[1] - self._previous[1]
        if self._relative:
            self._previous = position
        elif not self._baseline(window):
            return False
        if not math.isfinite(dx) or not math.isfinite(dy):
            self._previous = None
            return False
        self.mouse.velocity = (dx / size[1], -dy / size[1], 0.0)
        self.mouse.moving = bool(dx or dy)
        return True
