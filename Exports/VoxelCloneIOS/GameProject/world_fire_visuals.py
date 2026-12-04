"""Batch the public edition’s animated flame pennants by palette and frame."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
import heapq
import math
from pathlib import Path

from ursina import Entity, Mesh, Shader, Texture, camera, destroy, scene

from render_shaders import _FOG_FRAGMENT_LIBRARY, _install_root_shader_defaults
import settings as game_settings
from settings import FIRE_ANIMATION_TEXTURE_PATHS, PROFILE


FIRE_FRAMES_PER_SECOND = 20.0
FIRE_FRAME_COUNT = 32
DEFAULT_MAX_FIRE_POSITIONS = 512 if PROFILE == "rpi" else 2048
MAX_FIRE_POSITIONS = 4096
Cell = tuple[int, int, int]
Point = tuple[float, float, float]
_TEXTURE_LAYERS = ("fire_0", "fire_1", "soul_fire_0", "soul_fire_1")
_SIDE_OFFSETS = ((0, 0, -1), (1, 0, 0), (0, 0, 1), (-1, 0, 0))
_CEILING_OFFSET = (0, 1, 0)
_ATTACHMENTS = frozenset((*_SIDE_OFFSETS, _CEILING_OFFSET))


@dataclass(frozen=True, slots=True, order=True)
class _FireState:
    position: Cell
    kind: str = "fire"
    floor: bool = True
    attachments: tuple[Cell, ...] = ()


def _fire_state(value: object) -> _FireState:
    """Accept simulation-owned descriptors without importing gameplay state."""

    if isinstance(value, _FireState):
        return value
    if isinstance(value, Mapping):
        position = value["position"]
        kind, floor = value.get("kind", "fire"), value.get("floor", True)
        attachments = value.get("attachments", ())
    else:
        position = getattr(value, "position", value)
        kind, floor = getattr(value, "kind", "fire"), getattr(value, "floor", True)
        attachments = getattr(value, "attachments", ())
    if len(position) != 3:
        raise ValueError("A fire position requires three finite voxel coordinates")
    values = tuple(float(coordinate) for coordinate in position)
    if not all(math.isfinite(coordinate) for coordinate in values):
        raise ValueError("Fire coordinates must be finite")
    if kind not in ("fire", "soul_fire"):
        raise ValueError("Fire kind must be 'fire' or 'soul_fire'")
    directions = tuple(sorted(set(tuple(offset) for offset in attachments)))
    if any(direction not in _ATTACHMENTS for direction in directions):
        raise ValueError("Fire attachments must point to a side or ceiling neighbour")
    return _FireState(tuple(math.floor(coordinate) for coordinate in values),
                      str(kind), bool(floor), directions)

_VERTEX_SHADER = r"""#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelViewMatrix;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
varying vec2 fire_uv;
varying float v_cylindrical_distance;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    vec3 view_position = (p3d_ModelViewMatrix * p3d_Vertex).xyz;
    v_cylindrical_distance = max(length(view_position.xz), abs(view_position.y));
    fire_uv = p3d_MultiTexCoord0;
}
"""

_FRAGMENT_SHADER = r"""#version 120
uniform sampler2D p3d_Texture0;
varying vec2 fire_uv;
""" + _FOG_FRAGMENT_LIBRARY + r"""
void main() {
    vec4 texel = texture2D(p3d_Texture0, fire_uv);
    if (texel.a < 0.50) discard;
    // Fire is emissive; world fog still obscures its distant geometry.
    gl_FragColor = apply_atmosphere_fog(texel);
}
"""


@lru_cache(maxsize=1)
def _fire_shader() -> Shader:
    _install_root_shader_defaults()
    return Shader(language=Shader.GLSL, vertex=_VERTEX_SHADER, fragment=_FRAGMENT_SHADER)


@lru_cache(maxsize=1)
def _fire_textures() -> tuple[tuple[Texture, ...], ...]:
    """Share the generated animation frames across fire cells."""

    configured = {**FIRE_ANIMATION_TEXTURE_PATHS,
                  **game_settings.SOUL_FIRE_ANIMATION_TEXTURE_PATHS}
    layers = []
    for layer in _TEXTURE_LAYERS:
        paths = tuple(configured[layer])
        if len(paths) != FIRE_FRAME_COUNT:
            raise ValueError(f"{layer} requires {FIRE_FRAME_COUNT} existing animation frames")
        frames = []
        for source in paths:
            path = Path(source)
            if not path.is_file():
                raise FileNotFoundError(path)
            texture = Texture(str(path), filtering="nearest")
            texture.repeat = False
            frames.append(texture)
        layers.append(tuple(frames))
    return tuple(layers)


def _mesh_data(states: Iterable[object]):
    """Raise a wind-leaning pennant for each attached face, or a floor cluster."""
    batches = [([], [], []) for _ in _TEXTURE_LAYERS]
    uv_corners = ((0., 0.), (1., 0.), (1., 1.), (0., 1.))

    def pennant(layer, center, axis, reach, height, drift):
        vertices, uvs, triangles = batches[layer]
        start = len(vertices)
        x, y, z = center
        dx, dz = axis[0] * reach, axis[1] * reach
        # The narrower top edge leans with the same wind across the cell.
        vertices.extend(((x-dx,y,z-dz), (x+dx,y,z+dz),
                         (x+.63*dx+drift[0],y+height,z+.63*dz+drift[1]),
                         (x-.63*dx+drift[0],y+height,z-.63*dz+drift[1])))
        uvs.extend(uv_corners)
        triangles.extend(start+i for i in (0,1,2,0,2,3))

    for supplied in states:
        state = _fire_state(supplied)
        x, y, z = state.position
        base = 2 if state.kind == "soul_fire" else 0
        spin = (x + 3*z + 7*y) % 12 * math.pi / 6
        if state.floor:
            for index in range(3):
                angle = spin + index * math.tau / 3
                dx, dz = math.cos(angle), math.sin(angle)
                pennant(base + index % 2, (x+.5+.19*dx, y+.01, z+.5+.19*dz),
                        (-dz,dx), .32, .78 + index * .10, (.14*dx,.14*dz))
        for index, (nx, ny, nz) in enumerate(state.attachments):
            if ny:
                for side in (-1, 1):
                    pennant(base + int(side > 0), (x+.5+.17*side, y+.98, z+.5),
                            (0,1), .26, -.70, (-.1*side,.06))
            else:
                pennant(base + index%2, (x+.5+.46*nx, y+.03, z+.5+.46*nz),
                        (-nz,nx), .45, .90, (-.13*nx,-.13*nz))
    return tuple(batches)


class FireVisualController:
    """Render current fire cells with at most four entities and mesh buffers.

    Descriptors expose ``position``, ``kind``, ``floor`` and ``attachments``;
    attachments point from a fire cell toward its fuel neighbour. Plain voxel
    origins keep legacy normal floor-fire behaviour. An empty iterable clears
    every flame. Above the budget, nearest cells win independently of gameplay.
    """

    def __init__(self, *, parent=None, max_positions: int | None = None) -> None:
        limit = DEFAULT_MAX_FIRE_POSITIONS if max_positions is None else int(max_positions)
        if limit < 1 or limit > MAX_FIRE_POSITIONS:
            raise ValueError(f"max_positions must be between 1 and {MAX_FIRE_POSITIONS}")
        self.max_positions = limit
        self.positions: tuple[Cell, ...] = ()
        self.states: tuple[_FireState, ...] = ()
        self.frame_index = 0
        self._elapsed = 0.0
        self._disposed = False
        self.mesh_rebuild_count = 0
        self._textures = _fire_textures()
        self.root = Entity(parent=scene if parent is None else parent,
                           name="world_fire_visuals", model=None, collider=None, enabled=False)
        self.meshes = tuple(Mesh(vertices=[], triangles=[], uvs=[], static=False) for _ in _TEXTURE_LAYERS)
        self.batches = tuple(
            Entity(parent=self.root, name=f"world_{_TEXTURE_LAYERS[index]}", model=mesh,
                   shader=_fire_shader(), texture=self._textures[index][0], collider=None,
                   double_sided=True, enabled=False)
            for index, mesh in enumerate(self.meshes)
        )
        for entity, mesh in zip(self.batches, self.meshes):
            # Flame sprites use binary alpha. Cutout with depth writes
            # avoids both flame sorting artifacts and costly blended layers.
            for node in (entity, mesh):
                clear = getattr(node, "clear_transparency", None)
                if callable(clear):
                    clear()
                depth = getattr(node, "set_depth_write", None)
                if callable(depth):
                    depth(True)

    @property
    def active_count(self) -> int:
        return len(self.positions)

    def _select_states(self, states: Iterable[object]) -> tuple[_FireState, ...]:
        camera_position = tuple(getattr(camera, "world_position", camera.position))
        selected = {}
        heap = []
        for supplied in states:
            state = _fire_state(supplied)
            cell = state.position
            if cell in selected:
                selected[cell] = max(selected[cell], state)
                continue
            distance = sum((cell[axis] + .5 - camera_position[axis]) ** 2 for axis in range(3))
            entry = (-distance, -cell[0], -cell[1], -cell[2], cell)
            if len(heap) < self.max_positions:
                heapq.heappush(heap, entry)
                selected[cell] = state
            elif entry > heap[0]:
                removed = heapq.heapreplace(heap, entry)
                del selected[removed[-1]]
                selected[cell] = state
        return tuple(sorted(selected.values()))

    def update(self, positions: Iterable[object], dt: float) -> None:
        if self._disposed:
            return
        elapsed = float(dt)
        if not math.isfinite(elapsed) or elapsed < 0.0:
            raise ValueError("Fire animation dt must be finite and non-negative")
        selected = self._select_states(positions)
        if selected != self.states:
            for entity, mesh, (vertices, uvs, triangles) in zip(self.batches, self.meshes, _mesh_data(selected)):
                mesh.vertices, mesh.uvs, mesh.triangles = vertices, uvs, triangles
                generate = getattr(mesh, "generate", None)
                if callable(generate):
                    generate()
                entity.enabled = bool(vertices)
            self.states = selected
            self.positions = tuple(state.position for state in selected)
            self.mesh_rebuild_count += 1
        self.root.enabled = bool(selected)
        self._elapsed = (self._elapsed + elapsed) % (FIRE_FRAME_COUNT / FIRE_FRAMES_PER_SECOND)
        frame = int(self._elapsed * FIRE_FRAMES_PER_SECOND + 1.e-8) % FIRE_FRAME_COUNT
        if frame != self.frame_index:
            for index, entity in enumerate(self.batches):
                entity.texture = self._textures[index][frame]
            self.frame_index = frame

    def dispose(self) -> None:
        if self._disposed:
            return
        self.update((), 0.0)
        self._disposed = True
        self.root.enabled = False
        for entity in self.batches:
            entity.enabled = False
            entity.model = None
            entity.texture = None
            destroy(entity)
        destroy(self.root)
        self.batches = ()
        self.meshes = ()
        self._textures = ()


__all__ = ("FireVisualController",)
