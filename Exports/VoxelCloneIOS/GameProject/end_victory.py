"""Connect the dragon's victory toast and first return-portal end credits."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from ursina import Texture, application, camera, color, destroy, held_keys, mouse, time

import settings
from end_credits import EndCreditsOverlay
from ui import Entity, Text


class AdvancementToast(Entity):
    """Five-second journal entry panel; no experience/level state."""

    def __init__(self, *, parent: object, audio: object = None) -> None:
        super().__init__(parent=parent, name="dragon_advancement_toast", enabled=False)
        self.audio = audio
        self.remaining = 0.0
        self._elapsed = 0.0
        self._leaving = False
        self._disposed = False
        paths = getattr(settings, "GUI_TEXTURE_PATHS", {})
        textures = {}
        for name in ("advancement_toast", "dragon_victory_icon"):
            path = paths.get(name)
            if path is not None and Path(path).is_file():
                textures[name] = Texture(str(path), filtering="nearest")
        strings = {"heading": "Field journal", "title": "The island is quiet"}
        source = getattr(settings, "END_TEXT_PATHS", {}).get("advancement")
        if source is not None:
            try:
                entry = json.loads(Path(source).read_text(encoding="utf-8"))
                strings.update({key: str(entry[key]) for key in strings if key in entry})
                strings["heading"] = str(entry.get("header", strings["heading"]))
            except (OSError, ValueError, TypeError):
                pass
        self.panel = Entity(parent=self, model="quad", scale=(.48, .096),
                            texture=textures.get("advancement_toast"),
                            color=color.white if textures.get("advancement_toast") else color.rgb32(33, 33, 33),
                            position=(0, 0, .02), collider=None)
        self.icon = Entity(parent=self, model="quad", scale=(.066, .066),
                           position=(-.19, 0, 0), texture=textures.get("dragon_victory_icon"),
                           enabled="dragon_victory_icon" in textures, collider=None)
        self.heading = Text(parent=self, text=strings["heading"], origin=(-.5, .5),
                            position=(-.145, .029, -.01), scale=.78,
                            color=color.rgb32(255, 255, 85))
        self.title = Text(parent=self, text=strings["title"], origin=(-.5, .5),
                          position=(-.145, -.002, -.01), scale=.86, color=color.white)

    @property
    def active(self) -> bool:
        return self.remaining > 0 and not self._disposed

    def _sound(self, key: str) -> None:
        play = getattr(self.audio, "play_effect", None)
        if callable(play):
            play(key)

    def show(self) -> None:
        if self._disposed:
            return
        self.remaining, self._elapsed, self._leaving = 5.0, 0.0, False
        self.enabled = True
        self._sound("toast.in")
        self.tick(0.0)

    def tick(self, dt: float) -> None:
        if not self.active:
            return
        dt = max(0.0, min(float(dt), .25))
        self.remaining = max(0.0, self.remaining - dt)
        self._elapsed += dt
        if self.remaining <= .25 and not self._leaving:
            self._leaving = True
            self._sound("toast.out")
        visible = min(1.0, self._elapsed / .25, self.remaining / .25)
        self.position = (camera.aspect_ratio / 2 - .25 + .5 * (1 - visible), .436, -4)
        self.enabled = self.remaining > 0

    def dispose(self) -> None:
        self._disposed = True
        self.remaining = 0.0
        self.enabled = False
        destroy(self)


class EndVictoryController(Entity):
    """Own one modal pause and resume through the world's normal End return."""

    def __init__(self, world: object, player: object, ui: object,
                 interaction: object, mobs: object, *, viewmodel: object = None,
                 audio: object = None) -> None:
        super().__init__(name="end_victory", model=None, ignore_paused=True)
        self.world, self.player, self.ui = world, player, ui
        self.interaction, self.mobs = interaction, mobs
        self.viewmodel = viewmodel
        self.toast = AdvancementToast(parent=ui, audio=audio)
        self.overlay = EndCreditsOverlay(parent=camera.ui)
        self._continuation: Callable[[], bool] | None = None
        self._close_pending = False
        self._saved_state: tuple[bool, bool, bool, bool] | None = None
        self._disposed = False
        world.end_victory = self
        world.set_end_return_handler(self.begin_return)
        mobs.end_boss.set_victory_handler(self.on_victory)

    @property
    def active(self) -> bool:
        return self._continuation is not None

    def on_victory(self) -> None:
        if not self._disposed:
            self.toast.show()

    def begin_return(self, continuation: Callable[[], bool]) -> bool:
        if self._disposed:
            return False
        if self.active:
            return True
        if not self.overlay.begin(on_close=self._queue_close):
            self.ui.show_status("Could not open the field journal.", 3.0)
            return False
        self._continuation = continuation
        if getattr(self.interaction, "_inventory_open", False):
            self.interaction.input("e")
        self.interaction._mine_button_held = False
        self.interaction._cancel_mining()
        self.interaction._cancel_bow_draw()
        self._saved_state = (bool(application.paused), bool(self.ui.enabled),
                             bool(getattr(self.viewmodel, "enabled", False)),
                             bool(mouse.locked))
        self.ui.enabled = False
        if self.viewmodel is not None:
            self.viewmodel.enabled = False
        self.player.set_mouse_locked(False)
        application.paused = True
        return True

    def _queue_close(self) -> None:
        # Keep the input event that closed the overlay away from gameplay.
        self._close_pending = True

    def _restore_gameplay(self) -> None:
        state, self._saved_state = self._saved_state, None
        if state is None:
            return
        paused, ui_enabled, viewmodel_enabled, mouse_locked = state
        # Keys pressed while reading must not become movement/attacks on exit.
        for key in tuple(held_keys):
            held_keys[key] = 0
        self.ui.enabled = ui_enabled
        if self.viewmodel is not None:
            self.viewmodel.enabled = viewmodel_enabled
        self.player.set_mouse_locked(mouse_locked)
        application.paused = paused

    def _finish_return(self) -> None:
        continuation, self._continuation = self._continuation, None
        self._close_pending = False
        try:
            if continuation is not None and continuation():
                self.world.mark_end_credits_seen()
                self.world.save_now()
        finally:
            self._restore_gameplay()

    def update(self) -> None:
        if self._disposed:
            return
        if self._close_pending:
            self._finish_return()
            return
        dt = max(0.0, min(float(time.dt), .25))
        if self.active:
            self.overlay.tick(dt)
        elif not application.paused:
            self.toast.tick(dt)

    def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        self.world.set_end_return_handler(None)
        self.mobs.end_boss.set_victory_handler(None)
        self._continuation = None
        self._close_pending = False
        self.overlay.dispose()
        self.toast.dispose()
        self._restore_gameplay()
        self.enabled = False
        destroy(self)
