"""Original faceted beacon crystals and luminous portal surfaces for Voxel Clone.

Visible block records supply voxel coordinates, a block ID and an optional yaw.
The controller reuses non-colliding geometry for the closest visible objects.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
import heapq
import math

from ursina import Entity, Mesh, Shader, camera, destroy as destroy_entity, scene

from block_types import END_PORTAL, END_GATEWAY, END_CRYSTAL
from render_shaders import _FOG_FRAGMENT_LIBRARY, _install_root_shader_defaults
from settings import PROFILE


DEFAULT_MAX_END_OBJECT_POSITIONS = 64 if PROFILE == "rpi" else 256
MAX_END_OBJECT_POSITIONS = 1024
END_OBJECT_BLOCK_IDS = frozenset((END_PORTAL, END_GATEWAY, END_CRYSTAL))

_PORTAL_VERTEX = r"""#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelViewMatrix;
attribute vec4 p3d_Vertex;
varying vec3 surface;
varying float v_cylindrical_distance;
void main() {
    surface = p3d_Vertex.xyz;
    vec3 eye = (p3d_ModelViewMatrix * p3d_Vertex).xyz;
    v_cylindrical_distance = max(length(eye.xz),abs(eye.y));
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
}
"""

_PORTAL_FRAGMENT = r"""#version 120
uniform float end_clock;
uniform float is_gateway;
varying vec3 surface;
""" + _FOG_FRAGMENT_LIBRARY + r"""
void main() {
    // Both frequencies repeat at integer block boundaries, joining adjacent tiles.
    vec2 p = surface.xz + surface.y * vec2(0.33, 0.57);
    float wave = cos(6.2831853 * (p.x + p.y) + end_clock * 0.7);
    float crosswave = cos(6.2831853 * (2.0*p.y - p.x) - end_clock * 0.34);
    float ribbon = 1.0 - smoothstep(0.04, 0.3, abs(wave - 0.55 * crosswave));
    float spark = pow(max(0.0, wave * crosswave), 12.0);
    vec3 deep = mix(vec3(0.05,0.12,0.19),vec3(0.21,0.07,0.18),is_gateway);
    vec3 glow = mix(vec3(0.04,0.70,0.68),vec3(0.94,0.50,0.23),is_gateway);
    vec3 tint = deep + glow * (0.12 + 0.40*ribbon) + vec3(0.63,0.68,0.58)*spark;
    gl_FragColor = apply_atmosphere_fog(vec4(tint,1.0));
}
"""

_CRYSTAL_VERTEX = r"""#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelViewMatrix;
uniform float end_clock;
attribute vec4 p3d_Vertex;
attribute vec4 p3d_Color;
varying vec3 enamel;
varying float v_cylindrical_distance;
void main() {
    vec3 p = p3d_Vertex.xyz;
    if (p3d_Color.a > 0.5) {
        float a = end_clock * 0.58;
        p.xz = vec2(p.x * cos(a) - p.z * sin(a), p.x * sin(a) + p.z * cos(a));
        p.y += 0.13*sin(end_clock*1.65);
    }
    enamel = p3d_Color.rgb;
    vec4 point = vec4(p,1.0);
    vec3 eye = (p3d_ModelViewMatrix * point).xyz;
    v_cylindrical_distance = max(length(eye.xz),abs(eye.y));
    gl_Position = p3d_ModelViewProjectionMatrix * point;
}
"""

_CRYSTAL_FRAGMENT = r"""#version 120
varying vec3 enamel;
""" + _FOG_FRAGMENT_LIBRARY + r"""
void main() {
    gl_FragColor = apply_atmosphere_fog(vec4(enamel,1.0));
}
"""


@lru_cache(maxsize=1)
def _portal_shader() -> Shader:
    _install_root_shader_defaults()
    return Shader(language=Shader.GLSL, vertex=_PORTAL_VERTEX, fragment=_PORTAL_FRAGMENT)


@lru_cache(maxsize=1)
def _crystal_shader() -> Shader:
    _install_root_shader_defaults()
    return Shader(language=Shader.GLSL, vertex=_CRYSTAL_VERTEX, fragment=_CRYSTAL_FRAGMENT)


def crystal_bob(age_ticks: float) -> float:
    return 0.13 * math.sin(float(age_ticks) / 20.0 * 1.65)


def crystal_pose_point(point, role: int, age_ticks: float):
    x, y, z = point
    if not role:
        return x, y, z
    angle = float(age_ticks) / 20.0 * 0.58
    c, s = math.cos(angle), math.sin(angle)
    return x*c - z*s, y + crystal_bob(age_ticks), x*s + z*c


@lru_cache(maxsize=1)
def crystal_mesh_data():
    vertices, triangles, colors = [], [], []

    def facet(a, b, c, tint, role):
        start = len(vertices)
        vertices.extend((a, b, c))
        triangles.extend((start, start + 1, start + 2))
        colors.extend([(*tint, role)] * 3)

    def cut_stone(x, z, rings, sides, phase, palette, hovering):
        # A stack of rotated polygon rings describes the foot or a cut gemstone.
        levels = []
        for y, radius, twist in rings:
            level = []
            for side in range(sides):
                azimuth = math.tau * side / sides + phase + twist
                level.append((x + radius * math.cos(azimuth), y,
                              z + radius * math.sin(azimuth)))
            levels.append(level)
        for tier, (low, high) in enumerate(zip(levels, levels[1:])):
            for i in range(sides):
                j = (i + 1) % sides
                tint = palette[(i + 2*tier) % len(palette)]
                if low[i] != low[j]:
                    facet(low[i], high[i], low[j], tint, hovering)
                if high[i] != high[j]:
                    facet(low[j], high[i], high[j], tint, hovering)
        for ring in (levels[0], levels[-1]):
            if ring[0] != ring[1]:
                hub = (x, ring[0][1], z)
                for i in range(sides):
                    facet(hub, ring[i], ring[(i+1) % sides], palette[0], hovering)

    slate = ((.12,.15,.23),(.22,.28,.36),(.19,.21,.31),(.28,.29,.34))
    jade = ((.15,.77,.71),(.41,.89,.76),(.16,.55,.72),(.66,.95,.83),(.25,.68,.76))
    copper = ((.82,.38,.26),(.99,.69,.37),(.86,.47,.26),(.99,.81,.48))
    cut_stone(0, 0, [(0,.63,0),(.20,.69,0),(.38,.47,.08)], 8, .16, slate, 0.0)
    cut_stone(0, 0, [(1.08,0,0),(1.73,.41,.21),(2.44,.32,0),(2.99,0,0)],
              5, .15, jade, 1.0)
    for i in range(3):
        angle = math.tau * i / 3.0
        cut_stone(.54*math.cos(angle), .54*math.sin(angle),
                  [(1.47,0,0),(1.79,.15,0),(2.14,0,.2)], 4, angle, copper, 1.0)
    return vertices, [(0.0,0.0)] * len(vertices), triangles, colors


def portal_mesh_data(*, gateway=False):
    if not gateway:
        return [(0,.61,0),(0,.61,1),(1,.61,1),(1,.61,0)], [0,1,2,0,2,3]
    vertices = [(0,0,0),(1,0,0),(1,0,1),(0,0,1),
                (0,1,0),(1,1,0),(1,1,1),(0,1,1)]
    triangles = []
    for a,b,c,d in ((0,1,2,3),(4,7,6,5),(0,4,5,1),
                    (1,5,6,2),(2,6,7,3),(3,7,4,0)):
        triangles.extend((a,b,c,a,c,d))
    return vertices, triangles


@lru_cache(maxsize=3)
def _object_mesh(block_id: int) -> Mesh:
    if block_id == END_CRYSTAL:
        vertices, uvs, triangles, colors = crystal_mesh_data()
        mesh = Mesh(vertices=vertices, uvs=uvs, triangles=triangles, colors=colors, static=True)
        try:
            from panda3d.core import BoundingBox, Point3
            mesh.node().setBounds(BoundingBox(Point3(-.8,-.1,-.8),Point3(.8,3.3,.8)))
            mesh.node().setFinal(True)
        except (ImportError, AttributeError):
            pass
        return mesh
    vertices, triangles = portal_mesh_data(gateway=block_id == END_GATEWAY)
    return Mesh(vertices=vertices, triangles=triangles, static=True)


@dataclass(frozen=True, slots=True, order=True)
class EndObjectVisualState:
    position: tuple[float,float,float]
    block_id: int
    yaw: float = 0.0


def _state(value, position=None):
    if isinstance(value, int):
        block_id,yaw = value,0.0
    elif isinstance(value, Mapping):
        position = value.get("position",position)
        block_id,yaw = value["block_id"],value.get("yaw",0.0)
    else:
        position = getattr(value,"position",position)
        block_id,yaw = value.block_id,getattr(value,"yaw",0.0)
    if int(block_id) not in END_OBJECT_BLOCK_IDS:
        return None
    if position is None or len(position) != 3:
        raise ValueError("End visual position requires three finite coordinates")
    coordinates = tuple(float(v) for v in position)
    yaw = float(yaw)
    if not all(math.isfinite(v) for v in (*coordinates,yaw)):
        raise ValueError("End visual coordinates and yaw must be finite")
    return EndObjectVisualState(coordinates,int(block_id),yaw % 360.0)


def _retire(entity):
    entity.enabled = False
    entity.model = None
    entity.collider = None
    parent = getattr(entity,"parent",None)
    destroy_entity(entity)
    children = getattr(parent,"children",None)
    if isinstance(children,list) and entity in children:
        children.remove(entity)


class EndObjectVisualController:
    """Reuse one immutable model per kind and one entity per selected cell."""

    def __init__(self, *, parent=None, max_positions=None):
        limit = DEFAULT_MAX_END_OBJECT_POSITIONS if max_positions is None else int(max_positions)
        if not 1 <= limit <= MAX_END_OBJECT_POSITIONS:
            raise ValueError(f"max_positions must be between 1 and {MAX_END_OBJECT_POSITIONS}")
        self.max_positions = limit
        self.root = Entity(parent=scene if parent is None else parent,name="end_object_visuals",
                           model=None,collider=None,enabled=False)
        self.visuals = {}
        self.states = ()
        self.positions = ()
        self.elapsed = 0.0
        self._disposed = False

    def _select(self, states):
        try:
            focus = tuple(float(v) for v in camera.world_position)
        except (AttributeError,TypeError):
            focus = (0.0,0.0,0.0)
        source = states.items() if isinstance(states,Mapping) else ((None,v) for v in states)
        selected, heap = {}, []
        for position,value in source:
            state = _state(value,position)
            if state is None:
                continue
            cell = state.position
            if cell in selected:
                selected[cell] = max(state,selected[cell])
                continue
            distance = sum((cell[i] + .5 - focus[i])**2 for i in range(3))
            entry = (-distance,-cell[0],-cell[1],-cell[2],cell)
            if len(heap) < self.max_positions:
                heapq.heappush(heap,entry)
                selected[cell] = state
            elif entry > heap[0]:
                removed = heapq.heapreplace(heap,entry)
                del selected[removed[-1]]
                selected[cell] = state
        return tuple(sorted(selected.values()))

    def _create(self, state):
        crystal = state.block_id == END_CRYSTAL
        entity = Entity(parent=self.root,name=f"end_object_{state.block_id}",
                        model=None,collider=None,
                        shader=_crystal_shader() if crystal else _portal_shader(),
                        double_sided=True)
        # Ursina reparents a supplied Mesh and removes it on model=None.
        # Copy its NodePath wrapper so handles share immutable Geom buffers
        # while deleting one cannot steal/invalidate another's source model.
        entity.end_object_mesh = _object_mesh(state.block_id)
        entity.model = entity.end_object_mesh.copyTo(entity)
        if not crystal:
            entity.set_shader_input("is_gateway", float(state.block_id == END_GATEWAY))
        for node in (entity,entity.model):
            clear = getattr(node,"clear_transparency",None)
            if callable(clear):
                clear()
            depth = getattr(node,"set_depth_write",None)
            if callable(depth):
                depth(True)
        return entity

    @property
    def active_count(self):
        return len(self.visuals)

    def update(self, states: Iterable[object], dt: float):
        if self._disposed:
            return
        dt = float(dt)
        if not math.isfinite(dt) or dt < 0:
            raise ValueError("End visual dt must be finite and non-negative")
        selected = self._select(states)
        wanted = {state.position:state for state in selected}
        previous = {state.position:state for state in self.states}
        for position,entity in tuple(self.visuals.items()):
            if position not in wanted or previous[position].block_id != wanted[position].block_id:
                _retire(entity)
                del self.visuals[position]
        self.elapsed += dt
        for state in selected:
            entity = self.visuals.get(state.position)
            if entity is None:
                entity = self.visuals[state.position] = self._create(state)
            x,y,z = state.position
            entity.position = (x+.5,y,z+.5) if state.block_id == END_CRYSTAL else (x,y,z)
            entity.rotation_y = state.yaw if state.block_id == END_CRYSTAL else 0.0
            entity.set_shader_input("end_clock", self.elapsed)
        self.states = selected
        self.positions = tuple(state.position for state in selected)
        self.root.enabled = bool(selected)

    def clear(self):
        if not self._disposed:
            self.update((),0.0)

    def destroy(self):
        if self._disposed:
            return
        self.clear()
        self._disposed = True
        _retire(self.root)

    dispose = destroy
