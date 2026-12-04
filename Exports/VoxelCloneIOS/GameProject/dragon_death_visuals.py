"""Floating bands of light for the public edition’s dragon victory effect."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math

DRAGON_DEATH_SECONDS = 10.0
DRAGON_DEATH_RISE_SPEED = 2.0
@dataclass(frozen=True, slots=True)
class DeathRayGeometry:
    vertices: tuple
    colors: tuple
    ray_count: int
    progress: float


def death_ray_geometry(elapsed: float) -> DeathRayGeometry:
    """Two bands of floating amber and jade ribbons spiral out into the sky."""
    value = float(elapsed)
    progress = min(1.0, max(0.0, value / DRAGON_DEATH_SECONDS)) if math.isfinite(value) else 0
    vertices, colors = [], []
    alpha = math.sin(math.pi * progress) ** .65
    for ring in range(2):
        rgb = (.34, .94, .81) if ring == 0 else (1.0, .73, .37)
        for segment in range(11):
            angle = segment * math.tau / 11 + progress * (3 - 5 * ring)
            radius = (2.1 + ring * 2.2) + progress * (4 + 2 * ring)
            height = 1.8 * math.sin(angle * 2 + ring) + 4 * progress - ring * 2
            def point(offset, dy):
                return (radius * math.cos(angle + offset), height + dy,
                        radius * math.sin(angle + offset))
            leading = point(.31, .55)
            trailing = point(-.17, -.35)
            upper = point(0, .39)
            lower = point(0, -.40)
            vertices.extend((trailing, upper, leading, trailing, leading, lower))
            colors.extend((*rgb, alpha * opacity) for opacity in (.1, .9, .18, .1, .18, .7))
    return DeathRayGeometry(tuple(vertices), tuple(colors), 22, progress)


@lru_cache(maxsize=1)
def _ray_shader():
    from ursina import Shader
    # Vertex colors contain the radial alpha/color gradient. No inherited mob
    # inputs are required: this also runs under Panda 1.10.16's strict binding.
    return Shader(language=Shader.GLSL, vertex="""#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
attribute vec4 p3d_Color;
varying vec4 ray_color;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    ray_color = p3d_Color;
}
""", fragment="""#version 120
varying vec4 ray_color;
void main() { gl_FragColor = ray_color; }
""")


class DragonDeathVisuals:
    """A reusable mesh for two orbiting bands of light."""
    def __init__(self):
        from ursina import Entity, Mesh, scene
        from panda3d.core import ColorBlendAttrib, TransparencyAttrib
        self.mesh = Mesh(vertices=[(0, 0, 0)] * 3, colors=[(1, 0, 1, 0)] * 3,
                         mode="triangle", static=False)
        self.entity = Entity(parent=scene, name="dragon_victory_ribbons",
                             model=self.mesh, shader=_ray_shader(), collider=None,
                             double_sided=True, enabled=False)
        self.entity.setTransparency(TransparencyAttrib.MAlpha)
        self.entity.setAttrib(ColorBlendAttrib.make(ColorBlendAttrib.MAdd,
                                                    ColorBlendAttrib.OIncomingAlpha,
                                                    ColorBlendAttrib.OOne))
        # Panda uses one sorted transparent pass, so rays must not occlude one
        # another by writing transparent triangle depth .
        self.entity.setDepthWrite(False)
        self._disposed = False
        self.ray_count = 0

    def update(self, elapsed: float, position) -> None:
        if self._disposed:
            return
        geometry = death_ray_geometry(elapsed)
        self.ray_count = geometry.ray_count
        self.entity.enabled = 0 < geometry.progress < 1 and geometry.ray_count > 0
        if not self.entity.enabled:
            return
        self.entity.position = position
        self.mesh.vertices = list(geometry.vertices)
        self.mesh.colors = list(geometry.colors)
        self.mesh.generate()

    def hide(self) -> None:
        self.entity.enabled = False

    def dispose(self) -> None:
        if self._disposed:
            return
        from ursina import destroy
        self._disposed = True
        self.hide()
        destroy(self.entity)
