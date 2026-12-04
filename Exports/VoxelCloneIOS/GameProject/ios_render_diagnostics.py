"""Opt-in finite probes of the real game's existing terrain Geoms and context.

Remove ios_diagnostics.json or set its render flag false for the final build.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from time import monotonic

_enabled = False
_stages_enabled = False
_app = None
_started = None
_phase = -1
_targets = []
_snapshot_done = False
_snapshot_next = 0.0


def initialize(app):
    global _enabled, _stages_enabled, _app
    _app = app
    try:
        config = json.loads(Path(__file__).with_name("ios_diagnostics.json").read_text())
        _enabled = bool(config.get("render"))
        _stages_enabled = bool(config.get("stages"))
    except (OSError, ValueError, TypeError):
        _enabled = False
    if not _enabled or sys.platform != "emscripten":
        return
    import emscripten
    result = emscripten.run_script_string(r"""(() => {
      const gl = (typeof GLctx !== 'undefined' && GLctx) || Module.ctx;
      if (!gl) return 'no graphics context';
      window.__voxelGLTextureLog = [];
      for (const name of ['texImage2D', 'texStorage2D']) {
        const original = gl[name].bind(gl);
        gl[name] = function(...args) {
          const match = args[3] === 256 && args[4] > 32 && window.__voxelGLTextureLog.length < 32;
          const before = match ? gl.getError() : 0;
          const result = original(...args);
          if (match) window.__voxelGLTextureLog.push({call:name,internal:args[2],width:args[3],height:args[4],
            format:name === 'texImage2D' ? args[6] : null,type:name === 'texImage2D' ? args[7] : null,
            bytes:args[8] && args[8].byteLength,before,error:gl.getError()});
          return result;
        };
      }
      return JSON.stringify({version:gl.getParameter(gl.VERSION),maxTexture:gl.getParameter(gl.MAX_TEXTURE_SIZE)});
    })()""")
    print("[Voxel iOS GL trace] " + str(result), flush=True)


def _emit(label, payload):
    print("[Voxel iOS render " + label + "] " + json.dumps(payload, separators=(",", ":")), flush=True)


def _snapshot(world, player):
    import chunk_renderer
    from panda3d.core import GeomVertexReader
    ready = [value for value in world.renderers.values()
             if value.face_material_texture is not None and value.entities]
    if not ready:
        return False
    if sys.platform == "emscripten":
        import emscripten
        _emit("GL", json.loads(emscripten.run_script_string(
            "JSON.stringify(window.__voxelGLTextureLog || [])") or "[]"))
    source = Path(chunk_renderer.__file__)
    helper = chunk_renderer.ChunkRenderer._upload_face_material_image
    info = {"module": str(source), "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "helper_file": helper.__code__.co_filename, "helper_names": list(helper.__code__.co_names),
            "helper_excerpt": source.read_text()[source.read_text().find("def _upload_face_material_image"):][:750]}
    _emit("source", info)
    renderer = min(ready, key=lambda value: (value.origin[0] - player.x) ** 2 + (value.origin[2] - player.z) ** 2)
    texture = renderer.face_material_texture
    ram = bytes(texture.get_ram_image())
    components = texture.get_num_components()
    if components == 4:
        # Panda's native four-channel RAM layout is BGRA; shader samples RG.
        decoded = [ram[index + 2] + 256 * ram[index + 1] for index in range(0, len(ram) - 3, 4)]
    else:
        decoded = [ram[index] + 256 * ram[index + 1] for index in range(0, len(ram) - 1, 2)]
    expected = renderer.base_face_materials
    info = {"chunk": [renderer.chunk_x, renderer.chunk_z], "visible": renderer.visible,
            "texture": {"size": [texture.get_x_size(), texture.get_y_size()],
                        "format": int(texture.get_format()), "components": components,
                        "type": int(texture.get_component_type()), "ram_bytes": len(ram),
                        "raw_sample": list(ram[:32]),
                        "nonzero": sum(value != 0 for value in decoded),
                        "sample": [[index, value] for index, value in enumerate(decoded) if value][:16],
                        "expected_mismatches": sum(a != b for a, b in zip(decoded, expected)),
                        "ram_sha256": hashlib.sha256(ram).hexdigest()}, "entities": []}
    _emit("texture", {key: value for key, value in info.items() if key != "entities"})
    for group, entity in renderer.entities.items():
        record = {"group": group, "name": entity.name, "enabled": bool(entity.enabled),
                  "hidden": entity.is_hidden(), "stashed": entity.is_stashed(),
                  "position": list(entity.world_position), "scale": list(entity.world_scale),
                  "state": str(entity.get_state()), "bounds": str(entity.get_bounds())}
        shader = entity.get_shader()
        record["shader_error"] = None if shader is None else shader.get_error_flag()
        shader_input = entity.get_shader_input("face_material_map")
        texture_getter = getattr(shader_input, "get_texture", None)
        record["bound_face_texture"] = str(texture_getter() if callable(texture_getter) else shader_input)
        model = entity.model
        record["geoms"] = model.geomNode.get_num_geoms()
        if record["geoms"]:
            geom = model.geomNode.get_geom(0)
            vertices = geom.get_vertex_data()
            record["rows"] = vertices.get_num_rows()
            record["vertex_format"] = str(vertices.get_format())
            record["geom_valid"] = geom.check_valid()
            record["primitives"] = geom.get_num_primitives()
            record["indices"] = [[geom.get_primitive(i).get_min_vertex(), geom.get_primitive(i).get_max_vertex(),
                                  geom.get_primitive(i).get_num_vertices()] for i in range(geom.get_num_primitives())]
            for name in ("vertex", "normal"):
                reader = GeomVertexReader(vertices, name)
                record[name] = [list(reader.get_data3()) for _ in range(min(4, record["rows"]))]
        info["entities"].append(record)
    atlas = getattr(renderer.atlas_texture, "_texture", renderer.atlas_texture)
    info["atlas"] = {"size": [atlas.get_x_size(), atlas.get_y_size()], "format": int(atlas.get_format()),
                     "components": atlas.get_num_components(), "ram_bytes": atlas.get_ram_image_size()}
    info["camera"] = {"position": list(_app.camera.get_pos()), "lens": str(_app.camLens)}
    if sys.platform == "emscripten":
        import emscripten
        info["GL"] = json.loads(emscripten.run_script_string("JSON.stringify(window.__voxelGLTextureLog || [])") or "[]")
    _emit("snapshot", info)
    return True


def update(world, player):
    global _started, _phase, _snapshot_done, _snapshot_next, _targets
    if not _enabled or world is None or player is None or not world.renderers:
        return
    if not _snapshot_done and monotonic() >= _snapshot_next:
        _snapshot_next = monotonic() + 1.0
        try:
            _snapshot_done = bool(_snapshot(world, player))
        except Exception as exc:
            _emit("snapshot_error", {"type": type(exc).__name__, "message": str(exc)})
    if not _stages_enabled:
        return
    if _started is None:
        if sum(bool(chunk.mesh_built) for chunk in world.chunks.values()) < 25:
            return
        _started = monotonic()
        _targets = [(entity, entity.shader, entity.get_state()) for renderer in world.renderers.values()
                    for entity in renderer.entities.values()]
    phase = min(5, int((monotonic() - _started) / 10.0))
    if phase == _phase:
        return
    _phase = phase
    if phase == 0:
        _emit("phase", {"phase": phase, "name": "original", "targets": len(_targets)})
        return
    if phase == 5:
        for entity, shader, state in _targets:
            entity.shader = shader
            entity.set_state(state)
        _emit("phase", {"phase": phase, "name": "restored_original"})
        return
    from ursina import Shader
    from render_shaders import _VERTEX_SHADER
    vertex = _VERTEX_SHADER if phase == 1 else """#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
void main() { gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex; }
"""
    colors = {1: "vec4(1,0,0,1)", 2: "vec4(0,1,1,1)", 3: "vec4(0,1,0,1)", 4: "vec4(1,1,0,1)"}
    shader = Shader(name="ios_diagnostic_terrain_" + str(phase), language=Shader.GLSL, vertex=vertex,
                    fragment="#version 120\nvoid main() { gl_FragColor = " + colors[phase] + "; }")
    for entity, _, _ in _targets:
        entity.shader = shader
        if phase >= 3:
            entity.set_two_sided(True)
        if phase >= 4:
            entity.set_depth_test(False)
            entity.set_depth_write(False)
    _emit("phase", {"phase": phase, "name": {1: "red_original_vertex", 2: "cyan_position_only",
                   3: "green_position_two_sided", 4: "yellow_no_depth_test"}[phase]})
