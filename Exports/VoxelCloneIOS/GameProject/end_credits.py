"""The public edition’s original epilogue and closing credits."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Callable, Mapping

from ursina import camera, color, destroy

from ui import Entity, Text
import settings


@dataclass(frozen=True)
class CreditLine:
    text: str
    centered: bool = False
    heading: bool = False


def load_end_credits(paths: Mapping[str, Path]) -> list[CreditLine]:
    story = Path(paths["end"]).read_text(encoding="utf-8").splitlines()
    sections = json.loads(Path(paths["credits"]).read_text(encoding="utf-8"))
    closing = Path(paths["postcredits"]).read_text(encoding="utf-8").splitlines()
    if not story or not sections or not closing:
        raise ValueError("The closing sequence requires a story, credits, and a final line")
    lines = [CreditLine(line, centered=i == 0, heading=i == 0) for i, line in enumerate(story)]
    for section in sections:
        lines.extend([CreditLine(""), CreditLine(section["heading"], centered=True, heading=True)])
        lines.extend(CreditLine(line, centered=True) for line in section["lines"])
    lines.append(CreditLine(""))
    lines.extend(CreditLine(line, centered=True) for line in closing)
    return lines


def wrap_lines(lines: list[CreditLine], width: float, measure: Callable[[str], float]) -> list[CreditLine]:
    wrapped = []
    for line in lines:
        current = ""
        for word in line.text.split():
            proposal = (current + " " + word).lstrip()
            if current and measure(proposal) > width:
                wrapped.append(CreditLine(current, line.centered, line.heading))
                current = word
            else:
                current = proposal
        wrapped.append(CreditLine(current, line.centered, line.heading))
    return wrapped


class EndCreditsOverlay(Entity):
    """Root ticks this overlay explicitly; it never touches player or world state."""

    LINE_HEIGHT = .043
    TEXT_SCALE = 1.05
    COLUMN_WIDTH = 1.06
    TOP = .405
    BOTTOM = -.405
    SCROLL_SPEED = .0225
    ROW_COUNT = 22

    def __init__(self, *, parent=None, paths=None):
        super().__init__(parent=parent if parent is not None else camera.ui, enabled=False,
                         ignore_paused=True, z=-30)
        self.paths = paths if paths is not None else getattr(settings, "END_TEXT_PATHS", {
            key: settings.ASSET_DIR / "texts" / filename for key, filename in
            (("end", "end.txt"), ("credits", "credits.json"), ("postcredits", "postcredits.txt"))
        })
        self.active = False
        self.load_error = None
        self._disposed = False
        self._on_close = None
        self._space_held = False
        self._elapsed = 0.
        self._scroll = 0.
        self._lines = []
        self._backdrop = Entity(parent=self, model="quad", scale=(100, 100), color=color.rgb(0, 0, 0), z=.2)
        self._rows = [Text(parent=self, text="", scale=self.TEXT_SCALE, origin=(-.5, .5),
                           start_tag="\x01", end_tag="\x02", z=-.01, enabled=False)
                      for _ in range(self.ROW_COUNT)]
        self._hint = Text(parent=self, text="Esc  Return to world    ·    Space  Fast forward",
                          origin=(0, 0), position=(0, -.463, -.04), scale=.72,
                          color=color.rgba32(160, 160, 160, 255))
        self._measure = lambda value: len(value) * .0135
        try:
            from panda3d.core import TextNode
            metrics = TextNode("end-credit-metrics")
            metrics.setFont(self._rows[0].font)
            self._measure = lambda value: metrics.calcWidth(value) * self._rows[0].size * self.TEXT_SCALE
        except (ImportError, AttributeError, TypeError):
            pass  # Graphics-free tests retain a deterministic conservative metric.

    def begin(self, on_close=None) -> bool:
        if self._disposed or self.active:
            return False
        try:
            lines = load_end_credits(self.paths)
            self._lines = wrap_lines(lines, self.COLUMN_WIDTH, self._measure)
        except (OSError, ValueError, KeyError, TypeError, UnicodeError) as error:
            self.load_error = f"Could not load the epilogue: {error}"
            return False
        self.load_error = None
        self._on_close = on_close
        self._scroll = self._elapsed = 0.
        self._space_held = False
        self.active = self.enabled = True
        self._paint()
        return True

    def tick(self, dt: float) -> None:
        if not self.active or self._disposed:
            return
        dt = max(0., float(dt))
        if not math.isfinite(dt):
            return
        self._elapsed += dt
        self._scroll += dt * self.SCROLL_SPEED * (8 if self._space_held else 1)
        if self._scroll > len(self._lines) * self.LINE_HEIGHT + self.TOP - self.BOTTOM:
            self.close()
            return
        self._paint()

    def _paint(self) -> None:
        first = max(0, int((self._scroll - (self.TOP - self.BOTTOM)) / self.LINE_HEIGHT))
        for slot, row in enumerate(self._rows):
            index = first + slot
            y = self.BOTTOM + self._scroll - index * self.LINE_HEIGHT
            visible = index < len(self._lines) and self.BOTTOM <= y <= self.TOP
            row.enabled = visible
            if not visible:
                continue
            line = self._lines[index]
            row.x = -self._measure(line.text) / 2 if line.centered else -self.COLUMN_WIDTH / 2
            row.y = y
            if row.text != line.text:
                row.text = line.text
            row.color = color.rgb32(241, 197, 120) if line.heading else color.rgb32(211, 231, 217)

    def input(self, key: str) -> bool | None:
        if not self.active or self._disposed:
            return
        if key == "escape":
            self.close()
            return True
        elif key == "space":
            self._space_held = True
            return True
        elif key == "space up":
            self._space_held = False
            return True

    def close(self) -> None:
        if not self.active or self._disposed:
            return
        self.active = self.enabled = self._space_held = False
        callback, self._on_close = self._on_close, None
        if callback is not None:
            callback()

    def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        self.active = self.enabled = self._space_held = False
        self._on_close = None
        destroy(self)
