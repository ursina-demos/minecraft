"""Shaders for cross-texture greedy voxel rectangles and cheap lighting."""

from __future__ import annotations

import builtins
from types import MappingProxyType

from ursina import Shader

from face_material_map import (
    FACE_MAP_HEIGHT,
    FACE_MAP_WIDTH,
    X_FACE_ROW_OFFSET,
    X_FACE_ROWS_PER_PLANE,
    Y_FACE_ROW_OFFSET,
    Y_FACE_ROWS_PER_PLANE,
    Z_FACE_ROW_OFFSET,
    Z_FACE_ROWS_PER_PLANE,
    MATERIAL_TILE_STRIDE,
)
from block_lighting import MAX_SHADER_BLOCK_LIGHTS


MOB_SHADER_DEFAULTS = MappingProxyType({
    "mob_walk_phase": 0.0,
    "mob_walk_amount": 0.0,
    "mob_age_ticks": 0.0,
    "mob_attack_ticks": 0.0,
    "mob_bow_pose": 0.0,
    "mob_shulker_open": 0.0,
    "mob_carry_block": 0.0,
    "mob_seated": 0.0,
    "mob_seat_lower": 0.0,
    "mob_brightness": 1.0,
    "mob_hurt": 0.0,
    "mob_on_fire": 0.0,
    "mob_emissive_eyes": 0.0,
    "mob_light_origin": (0.0, 0.0, 0.0),
    "mob_leg_swing": 0.18,
    "mob_leg_cutoff": 0.0,
})


def initialize_mob_shader_inputs(entity) -> None:
    """Bind every mob uniform on an actor root, preserving existing values.

    Panda 1.10 requires actual ShaderInputs even for GLSL uniforms with an
    initializer. Keep the defaults on each actor: articulated parts and worn
    equipment inherit their owner's changing animation and damage inputs.
    Setting Shader.default_input would instead shadow those values on every
    child that receives the shader.
    """
    get_input = getattr(entity, "getShaderInput", None)
    known_inputs = getattr(entity, "_shader_inputs", {})
    for name, value in MOB_SHADER_DEFAULTS.items():
        present = bool(get_input(name)) if callable(get_input) else name in known_inputs
        if not present:
            entity.set_shader_input(name, value)


def _install_root_shader_defaults(*, mob: bool = False, sky: bool = False) -> None:
    """Install safe inherited values for direct-Panda and tool integrations.

    Ursina entities normally receive atmosphere inputs from ``scene`` and mob
    inputs from ``MobManager``.  Some asset/offscreen tools attach geometry
    directly to Panda's global render root, though, so active custom uniforms
    need harmless defaults there to remain backwards-compatible.
    """

    root = getattr(builtins, "render", None)
    setter = getattr(root, "setShaderInput", None)
    if not callable(setter):
        return
    defaults: dict[str, object] = {
        "atmosphere_fog_enabled": 0.0,
        "atmosphere_fog_color": (0.0, 0.0, 0.0, 0.0),
        "atmosphere_fog_start": 0.0,
        "atmosphere_fog_end": 1.0,
        "atmosphere_light_color": (1.0, 1.0, 1.0, 1.0),
        "atmosphere_underwater": 0.0,
        "atmosphere_underwater_fog_color": (
            5.0 / 255.0,
            5.0 / 255.0,
            51.0 / 255.0,
            1.0,
        ),
        "block_light_count": 0.0,
        "mob_light_origin": (0.0, 0.0, 0.0),
    }
    for index in range(MAX_SHADER_BLOCK_LIGHTS):
        defaults[f"block_light_position_radius_{index}"] = (0.0, 0.0, 0.0, 0.0)
        defaults[f"block_light_color_strength_{index}"] = (0.0, 0.0, 0.0, 0.0)
    if mob:
        defaults.update({
            "mob_hurt": 0.0,
            "mob_on_fire": 0.0,
            "mob_emissive_eyes": 0.0,
            "mob_shulker_open": 0.0,
            "mob_seated": 0.0,
            "mob_seat_lower": 0.0,
        })
    if sky:
        defaults.update({
            "sky_zenith_color": (0.41, 0.70, 0.85, 1.0),
            "sky_horizon_color": (0.76, 0.87, 0.85, 1.0),
            "sky_sun_direction": (0.0, 1.0, 0.0),
            "sky_sun_tangent": (0.0, 0.0, -1.0),
            "sky_star_rotation": 0.0,
            "sky_star_brightness": 0.0,
            "sky_sunrise_color": (1.0, 0.7, 0.2, 0.0),
        })
    for name, value in defaults.items():
        try:
            if isinstance(value, tuple):
                setter(name, *value)
            else:
                setter(name, value)
        except (AssertionError, TypeError):
            # A minimal stub or alternate Panda build may expose a narrower
            # overload set.  Entity-local runtime inputs still take precedence.
            pass
from settings import (
    ATLAS_HALF_TEXEL,
    ATLAS_TILES_X,
    ATLAS_TILES_Y,
    CHUNK_HEIGHT,
    CHUNK_SIZE_X,
    CHUNK_SIZE_Z,
)


_VERTEX_SHADER = r"""
#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelViewMatrix;
attribute vec4 p3d_Vertex;
attribute vec3 p3d_Normal;
attribute vec2 p3d_MultiTexCoord0;
varying vec3 v_local_pos;
varying vec3 v_normal;
varying vec2 v_face_uv;
varying float v_explicit_uv;
varying vec2 v_model_uv;
varying float v_material_override;
varying float v_mirror_u;
varying float v_light;
varying float v_view_distance;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    vec3 view_position = (p3d_ModelViewMatrix * p3d_Vertex).xyz;
    v_view_distance = length(view_position);
    v_local_pos = p3d_Vertex.xyz;
    float source_normal_length = length(p3d_Normal);
    float packed_material = (source_normal_length - 2.0) * 2048.0;
    v_material_override = source_normal_length > 1.5
        ? floor(packed_material + 0.5) : 0.0;
    // A quarter-unit fractional marker carries the rare horizontal UV mirror
    // used by the back of the two-sided ladder plane without another vertex
    // attribute.  Ordinary custom materials have an integer payload.
    v_mirror_u = source_normal_length > 1.5
        ? step(0.125, packed_material - v_material_override) : 0.0;
    v_normal = normalize(p3d_Normal);
    // Greedy face UVs are exactly the two in-plane local coordinates, so they
    // are derivable from position + normal.  Omitting a stored UV attribute
    // cuts the terrain vertex bandwidth by 25 percent.
    // Material overrides deliberately enlarge p3d_Normal.  Choose projected
    // UV axes from the normalized direction so this exactly matches the
    // fragment shader's face-map orientation for tilted custom quads.
    vec3 absolute_normal = abs(v_normal);
    if (absolute_normal.x > 0.5) {
        v_face_uv = p3d_Vertex.zy;
    } else if (absolute_normal.y > 0.5) {
        v_face_uv = p3d_Vertex.xz;
    } else {
        v_face_uv = p3d_Vertex.xy;
    }
    // Authored object UVs carry a +2 marker to distinguish them from terrain.
    v_explicit_uv = step(1.5, p3d_MultiTexCoord0.x);
    v_model_uv = vec2(p3d_MultiTexCoord0.x - 2.0, p3d_MultiTexCoord0.y);
    vec3 n = normalize(p3d_Normal);
    vec3 sun = normalize(vec3(-0.44, 0.80, 0.36));
    float bounce = 0.14 * (n.y * 0.5 + 0.5);
    v_light = 0.57 + bounce + 0.29 * max(dot(n, sun), 0.0);
}
"""

_BLOCK_LIGHT_UNIFORM_DECLARATIONS = "\n".join(
    (
        f"uniform vec4 block_light_position_radius_{index} = vec4(0.0);\n"
        f"uniform vec4 block_light_color_strength_{index} = vec4(0.0);"
    )
    for index in range(MAX_SHADER_BLOCK_LIGHTS)
)

_BLOCK_LIGHT_SAMPLE_LINES = "\n".join(
    (
        "    result = max(result, block_light_candidate(source, "
        f"block_light_position_radius_{index}, "
        f"block_light_color_strength_{index}, "
        f"step({float(index) + 0.5:.1f}, block_light_count)));"
    )
    for index in range(MAX_SHADER_BLOCK_LIGHTS)
)

# Terrain and actors use the same falloff and colour, independent of the sun.
# Actor vertex shaders supply world positions relative to their light snapshot
# origin; the terrain already stores vertices relative to its chunk origin.
_BLOCK_LIGHT_FRAGMENT_LIBRARY = f"""
uniform float block_light_count = 0.0;
{_BLOCK_LIGHT_UNIFORM_DECLARATIONS}
varying vec3 v_local_pos;

vec3 block_light_candidate(
    vec3 source,
    vec4 position_radius,
    vec4 color_strength,
    float enabled
) {{
    float radius = max(position_radius.w, 0.0001);
    float remaining = clamp(
        1.0 - length(v_local_pos - position_radius.xyz) / radius,
        0.0,
        1.0
    );
    float strength = remaining * remaining * color_strength.a * enabled;
    // Keep block colours readable while allowing warm lantern/torch/lava
    // chroma to remain obvious in deep night and enclosed darkness.
    vec3 tint = mix(vec3(1.0), color_strength.rgb, 0.38);
    return source * tint * (1.38 * strength);
}}

vec3 apply_block_lights(vec3 source, vec3 environment_lit) {{
    vec3 result = environment_lit;
{_BLOCK_LIGHT_SAMPLE_LINES}
    return min(result, vec3(1.0));
}}
"""

_FRAGMENT_PREFIX = f"""#version 120
uniform sampler2D p3d_Texture0;
uniform sampler2D face_material_map;
uniform float world_brightness;
{_BLOCK_LIGHT_FRAGMENT_LIBRARY}
uniform float atmosphere_fog_enabled = 0.0;
uniform vec4 atmosphere_fog_color = vec4(0.0);
uniform float atmosphere_fog_start = 0.0;
uniform float atmosphere_fog_end = 1.0;
uniform vec4 atmosphere_light_color = vec4(1.0);
uniform float atmosphere_underwater = 0.0;
uniform vec4 atmosphere_underwater_fog_color = vec4(0.0196, 0.0196, 0.2, 1.0);
varying vec3 v_normal;
varying vec2 v_face_uv;
varying float v_explicit_uv;
varying vec2 v_model_uv;
varying float v_material_override;
varying float v_mirror_u;
varying float v_light;
varying float v_view_distance;

const float FACE_MAP_WIDTH = {float(FACE_MAP_WIDTH):.1f};
const float FACE_MAP_HEIGHT = {float(FACE_MAP_HEIGHT):.1f};
const float X_FACE_ROW_OFFSET = {float(X_FACE_ROW_OFFSET):.1f};
const float X_FACE_ROWS_PER_PLANE = {float(X_FACE_ROWS_PER_PLANE):.1f};
const float Y_FACE_ROW_OFFSET = {float(Y_FACE_ROW_OFFSET):.1f};
const float Y_FACE_ROWS_PER_PLANE = {float(Y_FACE_ROWS_PER_PLANE):.1f};
const float Z_FACE_ROW_OFFSET = {float(Z_FACE_ROW_OFFSET):.1f};
const float Z_FACE_ROWS_PER_PLANE = {float(Z_FACE_ROWS_PER_PLANE):.1f};
const float CHUNK_X = {float(CHUNK_SIZE_X):.1f};
const float CHUNK_Y = {float(CHUNK_HEIGHT):.1f};
const float CHUNK_Z = {float(CHUNK_SIZE_Z):.1f};
const float ATLAS_X = {float(ATLAS_TILES_X):.1f};
const float ATLAS_Y = {float(ATLAS_TILES_Y):.1f};
const float ATLAS_HALF_TEXEL = {float(ATLAS_HALF_TEXEL):.10f};
const float MATERIAL_TILE_STRIDE = {float(MATERIAL_TILE_STRIDE):.1f};
vec3 apply_environment_light(vec3 source, float brightness) {{
    // Normalize chroma so the time-of-day brightness remains independent.
    float peak = max(
        max(atmosphere_light_color.r, atmosphere_light_color.g),
        max(atmosphere_light_color.b, 0.0001)
    );
    vec3 chroma = atmosphere_light_color.rgb / peak;
    vec3 lit = source * brightness * chroma;
    float underwater = clamp(atmosphere_underwater, 0.0, 1.0);
    return mix(lit, lit * vec3(0.48, 0.68, 1.0), underwater * 0.55);
}}

vec4 apply_atmosphere_fog(vec4 source) {{
    float underwater = clamp(atmosphere_underwater, 0.0, 1.0);
    float fog_start = mix(atmosphere_fog_start, 0.0, underwater);
    float fog_end = mix(
        atmosphere_fog_end,
        min(atmosphere_fog_end, 24.0),
        underwater
    );
    float fog_value = smoothstep(fog_start, max(fog_end, fog_start + 0.001),
                                 v_view_distance) * clamp(atmosphere_fog_enabled, 0.0, 1.0);
    vec3 fog_color = mix(
        atmosphere_fog_color.rgb,
        atmosphere_underwater_fog_color.rgb,
        underwater
    );
    return vec4(mix(source.rgb, fog_color, fog_value), source.a);
}}

vec2 face_map_texel() {{
    // Native decorative models may extend beyond their owner's chunk. Their
    // visibility gate stays on its nearest valid boundary plane and cell.
    vec2 cell = floor(v_face_uv + vec2(0.00001));
    vec3 absolute_normal = abs(v_normal);
    if (absolute_normal.x > 0.5) {{
        cell = clamp(
            cell,
            vec2(0.0),
            vec2(CHUNK_Z - 1.0, CHUNK_Y - 1.0)
        );
        float plane = clamp(floor(v_local_pos.x + 0.5), 0.0, CHUNK_X);
        // X face UV axes are (Z, Y).  Keep all intermediate values <= 1023
        // so this remains exact even on lower-precision fragment hardware.
        float within_plane = cell.y * CHUNK_Z + cell.x;
        return vec2(
            mod(within_plane, FACE_MAP_WIDTH),
            X_FACE_ROW_OFFSET + plane * X_FACE_ROWS_PER_PLANE
                + floor(within_plane / FACE_MAP_WIDTH)
        );
    }}
    if (absolute_normal.y > 0.5) {{
        cell = clamp(
            cell,
            vec2(0.0),
            vec2(CHUNK_X - 1.0, CHUNK_Z - 1.0)
        );
        // Fractional liquid tops still belong to the upper voxel boundary;
        // ordinary integer planes retain exactly the same addressing.
        float plane = v_normal.y > 0.0
            ? ceil(v_local_pos.y - 0.00001)
            : floor(v_local_pos.y + 0.00001);
        plane = clamp(plane, 0.0, CHUNK_Y);
        // A complete XZ layer is exactly one 256-texel row.
        float within_plane = cell.y * CHUNK_X + cell.x;
        return vec2(
            mod(within_plane, FACE_MAP_WIDTH),
            Y_FACE_ROW_OFFSET + plane * Y_FACE_ROWS_PER_PLANE
        );
    }}
    cell = clamp(
        cell,
        vec2(0.0),
        vec2(CHUNK_X - 1.0, CHUNK_Y - 1.0)
    );
    float plane = clamp(floor(v_local_pos.z + 0.5), 0.0, CHUNK_Z);
    // Z face UV axes are (X, Y).
    float within_plane = cell.y * CHUNK_X + cell.x;
    return vec2(
        mod(within_plane, FACE_MAP_WIDTH),
        Z_FACE_ROW_OFFSET + plane * Z_FACE_ROWS_PER_PLANE
            + floor(within_plane / FACE_MAP_WIDTH)
    );
}}

float stored_material() {{
    // Even quads with a vertex-packed material remain governed by their
    // shared face-map cell.  Dirty-preview and door-transition masks can thus
    // hide stale custom geometry by writing zero, while a non-zero neighboring
    // cube material is free to keep ownership of the same map cell.
    vec2 texel = face_map_texel() + vec2(0.5);
    vec2 lookup_uv = texel / vec2(FACE_MAP_WIDTH, FACE_MAP_HEIGHT);
    vec2 material_bytes = floor(
        texture2D(face_material_map, lookup_uv).rg * 255.0 + vec2(0.5)
    );
    float mapped_material = material_bytes.r + material_bytes.g * 256.0;
    if (mapped_material < 0.5) {{
        return 0.0;
    }}
    if (v_material_override > 0.5) {{
        return floor(v_material_override + 0.5);
    }}
    return mapped_material;
}}

vec2 repeated_rotated_uv(float rotation) {{
    vec2 uv = v_face_uv;
    if (v_explicit_uv > 0.5) {{
        return clamp(v_model_uv, vec2(0.0), vec2(1.0));
    }}
    if (v_mirror_u > 0.5) {{
        uv.x = -uv.x;
    }}
    if (rotation < 0.5) {{
        // unchanged
    }} else if (rotation < 1.5) {{
        uv = vec2(uv.y, -uv.x);
    }} else if (rotation < 2.5) {{
        uv = vec2(-uv.x, -uv.y);
    }} else {{
        uv = vec2(-uv.y, uv.x);
    }}
    return fract(uv + vec2(0.00001));
}}

vec4 atlas_texel(float material_value) {{
    float tile = mod(material_value, MATERIAL_TILE_STRIDE);
    float rotation = floor(material_value / MATERIAL_TILE_STRIDE);
    float tile_x = mod(tile, ATLAS_X);
    float png_row = floor(tile / ATLAS_X);
    float atlas_row = (ATLAS_Y - 1.0) - png_row;
    vec2 tile_size = vec2(1.0 / ATLAS_X, 1.0 / ATLAS_Y);
    vec2 tile_min = vec2(tile_x, atlas_row) * tile_size + vec2(ATLAS_HALF_TEXEL);
    vec2 tile_max = vec2(tile_x + 1.0, atlas_row + 1.0) * tile_size
                    - vec2(ATLAS_HALF_TEXEL);
    vec2 uv = repeated_rotated_uv(rotation);
    return texture2D(
        p3d_Texture0,
        mix(tile_min, tile_max, uv)
    );
}}
"""

_OPAQUE_FRAGMENT_SHADER = _FRAGMENT_PREFIX + r"""
void main() {
    float material_value = stored_material() - 1.0;
    if (material_value < -0.5) discard;
    vec4 texel = atlas_texel(material_value);
    // Flowers, webbing and window cutouts preserve depth in their open areas.
    if (texel.a < 0.10) discard;
    float face_light = v_light;
    vec3 lit = apply_block_lights(
        texel.rgb * (0.55 + 0.45 * face_light),
        apply_environment_light(texel.rgb * face_light, world_brightness)
    );
    gl_FragColor = apply_atmosphere_fog(vec4(lit, 1.0));
}
"""

_GLASS_FRAGMENT_SHADER = _FRAGMENT_PREFIX + r"""
void main() {
    float material_value = stored_material() - 1.0;
    if (material_value < -0.5) discard;
    vec4 texel = atlas_texel(material_value);
    if (texel.a <= 0.0) discard;
    vec3 lit = apply_block_lights(
        texel.rgb * (0.55 + 0.45 * v_light),
        apply_environment_light(texel.rgb * v_light, world_brightness)
    );
    // Stained glass keeps the source texture's alpha. It shares world light
    // and fog with solid blocks, without water's tint, waves or alpha override.
    gl_FragColor = apply_atmosphere_fog(vec4(lit, texel.a));
}
"""

_WATER_FRAGMENT_SHADER = _FRAGMENT_PREFIX + r"""
uniform float water_alpha;
uniform float water_time = 0.0;

vec4 flowing_atlas_texel(float material_value) {
    float tile = mod(material_value, MATERIAL_TILE_STRIDE);
    float rotation = floor(material_value / MATERIAL_TILE_STRIDE);
    float tile_x = mod(tile, ATLAS_X);
    float png_row = floor(tile / ATLAS_X);
    float atlas_row = (ATLAS_Y - 1.0) - png_row;
    vec2 tile_size = vec2(1.0 / ATLAS_X, 1.0 / ATLAS_Y);
    vec2 tile_min = vec2(tile_x, atlas_row) * tile_size + vec2(ATLAS_HALF_TEXEL);
    vec2 tile_max = vec2(tile_x + 1.0, atlas_row + 1.0) * tile_size
                    - vec2(ATLAS_HALF_TEXEL);
    vec2 direction = mix(
        vec2(0.0, 0.030),
        vec2(0.021, 0.014),
        step(0.5, abs(v_normal.y))
    );
    vec2 animated_uv = fract(
        repeated_rotated_uv(rotation) + direction * water_time
    );
    return texture2D(p3d_Texture0, mix(tile_min, tile_max, animated_uv));
}

void main() {
    float material_value = stored_material() - 1.0;
    if (material_value < -0.5) discard;
    vec4 texel = flowing_atlas_texel(material_value);
    float ripple = 0.965 + 0.035 * sin(
        (v_local_pos.x + v_local_pos.z) * 4.0 + water_time * 2.2
    );
    vec3 local_source = texel.rgb * ripple * (0.82 + 0.18 * v_light);
    vec3 lit = apply_block_lights(
        local_source,
        apply_environment_light(local_source, world_brightness)
    );
    gl_FragColor = apply_atmosphere_fog(vec4(lit, water_alpha));
}
"""

_FOG_FRAGMENT_LIBRARY = r"""
uniform float atmosphere_fog_enabled = 0.0;
uniform vec4 atmosphere_fog_color = vec4(0.0);
uniform float atmosphere_fog_start = 0.0;
uniform float atmosphere_fog_end = 1.0;
uniform vec4 atmosphere_light_color = vec4(1.0);
uniform float atmosphere_underwater = 0.0;
uniform vec4 atmosphere_underwater_fog_color = vec4(0.0196, 0.0196, 0.2, 1.0);
varying float v_view_distance;

vec3 apply_environment_light(vec3 source, float brightness) {
    float peak = max(
        max(atmosphere_light_color.r, atmosphere_light_color.g),
        max(atmosphere_light_color.b, 0.0001)
    );
    vec3 chroma = atmosphere_light_color.rgb / peak;
    vec3 lit = source * brightness * chroma;
    float underwater = clamp(atmosphere_underwater, 0.0, 1.0);
    return mix(lit, lit * vec3(0.48, 0.68, 1.0), underwater * 0.55);
}

vec4 apply_atmosphere_fog(vec4 source) {
    float underwater = clamp(atmosphere_underwater, 0.0, 1.0);
    float fog_start = mix(atmosphere_fog_start, 0.0, underwater);
    float fog_end = mix(
        atmosphere_fog_end,
        min(atmosphere_fog_end, 24.0),
        underwater
    );
    float fog_value = smoothstep(fog_start, max(fog_end, fog_start + 0.001),
                                 v_view_distance) * clamp(atmosphere_fog_enabled, 0.0, 1.0);
    vec3 fog_color = mix(
        atmosphere_fog_color.rgb,
        atmosphere_underwater_fog_color.rgb,
        underwater
    );
    return vec4(mix(source.rgb, fog_color, fog_value), source.a);
}
"""

_VERTEX_COLOR_SHADER = r"""
#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelViewMatrix;
uniform mat4 p3d_ModelMatrix;
uniform vec3 mob_light_origin = vec3(0.0);
uniform float mob_walk_phase;
uniform float mob_walk_amount;
uniform float mob_leg_swing;
uniform float mob_leg_cutoff;
attribute vec4 p3d_Vertex;
attribute vec4 p3d_Color;
varying vec4 v_color;
varying float v_view_distance;
varying vec3 v_local_pos;

vec4 animated_mob_vertex(vec4 vertex) {
    vec3 p = vertex.xyz;
    float leg_mask = step(p.y, mob_leg_cutoff) * step(0.055, abs(p.x));
    float pair = mix(-1.0, 1.0, step(0.0, p.x * (p.z + 0.001)));
    float gait = sin(mob_walk_phase) * mob_leg_swing * mob_walk_amount;
    p.z += gait * pair * leg_mask;
    p.y += abs(sin(mob_walk_phase * 2.0)) * 0.025 * mob_walk_amount;
    return vec4(p, vertex.w);
}

void main() {
    vec4 animated_vertex = animated_mob_vertex(p3d_Vertex);
    gl_Position = p3d_ModelViewProjectionMatrix * animated_vertex;
    v_local_pos = (p3d_ModelMatrix * animated_vertex).xyz - mob_light_origin;
    vec3 view_position = (p3d_ModelViewMatrix * animated_vertex).xyz;
    v_view_distance = length(view_position);
    v_color = p3d_Color;
}
"""

_VERTEX_COLOR_FRAGMENT = r"""
#version 120
uniform float mob_brightness;
uniform float mob_hurt = 0.0;
uniform float mob_on_fire = 0.0;
uniform float mob_walk_phase;
varying vec4 v_color;
""" + _FOG_FRAGMENT_LIBRARY + _BLOCK_LIGHT_FRAGMENT_LIBRARY + r"""
void main() {
    vec3 lit = apply_block_lights(
        v_color.rgb,
        apply_environment_light(v_color.rgb, mob_brightness)
    );
    vec3 hurt = mix(lit, vec3(1.0, 0.08, 0.08), clamp(mob_hurt, 0.0, 1.0) * 0.72);
    float fire_flicker = 0.16 + 0.05 * (0.5 + 0.5 * sin(mob_walk_phase * 0.9));
    vec3 heated = mix(
        hurt,
        vec3(1.0, 0.24, 0.03),
        clamp(mob_on_fire, 0.0, 1.0) * fire_flicker
    );
    gl_FragColor = apply_atmosphere_fog(vec4(heated, v_color.a));
}
"""

_MOB_TEXTURE_VERTEX_SHADER = r"""
#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelViewMatrix;
uniform mat4 p3d_ModelMatrix;
uniform vec3 mob_light_origin = vec3(0.0);
uniform float mob_walk_phase;
uniform float mob_walk_amount;
uniform float mob_age_ticks;
uniform float mob_attack_ticks;
uniform float mob_bow_pose;
uniform float mob_shulker_open = 0.0;
uniform float mob_carry_block = 0.0;
uniform float mob_seated = 0.0;
uniform float mob_seat_lower = 0.0;
attribute vec4 p3d_Vertex;
attribute vec4 p3d_Color;
attribute vec2 p3d_MultiTexCoord0;
varying vec4 v_color;
varying vec2 v_mob_uv;
varying float v_view_distance;
varying vec3 v_local_pos;

// Each face of a rigid part carries the same joint position and semantic id.
vec3 joint_rotation(vec3 offset, vec3 angles) {
    if (angles.x != 0.0) {
        float c = cos(angles.x), s = sin(angles.x);
        offset.yz = mat2(c, s, -s, c) * offset.yz;
    }
    if (angles.y != 0.0) {
        float c = cos(angles.y), s = sin(angles.y);
        offset.xz = mat2(c, -s, s, c) * offset.xz;
    }
    if (angles.z != 0.0) {
        float c = cos(angles.z), s = sin(angles.z);
        offset.xy = mat2(c, s, -s, c) * offset.xy;
    }
    return offset;
}

vec3 seated_angles(float role, float side) {
    // Match mob_seat_pose.seated_pose_point, used for passenger selection.
    if (role == 4.0 || role == 5.0) return vec3(-1.08, side * 0.16, 0.0);
    if (role == 2.0 || role == 3.0) {
        return vec3(mob_seat_lower > 1.2 ? -1.15 : -0.75, 0.0,
                    mob_carry_block > 0.5 ? side * 0.12 : 0.0);
    }
    return vec3(0.0);
}

void main() {
    float role = floor(p3d_Color.a + 0.5);
    float side = mod(role, 2.0) * 2.0 - 1.0;
    bool long_leg = role >= 34.0 && role <= 37.0;
    bool lower_leg = long_leg && role >= 36.0;
    if (long_leg) role = 4.0 + mod(role, 2.0);
    vec3 joint = p3d_Color.rgb;
    vec3 angles = vec3(0.0);
    vec3 travel = vec3(0.0);
    if (mob_seated > 0.5) {
        angles = long_leg ? vec3(-1.62 + side * 0.06, -side * 0.23, 0.0)
                          : seated_angles(role, side);
        travel.y = -mob_seat_lower;
    } else {
        float effort = clamp(mob_walk_amount, 0.0, 1.4);
        float phase = mob_walk_phase * 0.87;
        float stride = (sin(phase) + 0.10 * sin(2.0 * phase)) * effort;
        float strike = sin(clamp(mob_attack_ticks * 0.10, 0.0, 1.0) * 3.141593);
        if (role == 1.0) {
            angles.x = 0.045 * sin(2.0 * phase) * effort;
        } else if (role >= 2.0 && role < 4.0) {
            angles.x = side * stride * 0.63;
            if (mob_carry_block > 0.5) {
                angles = vec3(-0.88, 0.0, side * 0.12);
            } else if (mob_bow_pose > 0.5) {
                angles = vec3(-1.26 + 0.16 * side, 0.24 + 0.17 * side, 0.0);
            } else {
                angles.x -= strike * (1.45 - 0.30 * side);
                angles.z = side * 0.15 * strike;
            }
        } else if (role >= 4.0 && role < 6.0) {
            angles.x = -side * stride * 0.85;
        } else if (role >= 6.0 && role < 10.0) {
            // Fore and hind pairs step just out of phase on each side.
            float lag = role >= 8.0 ? 2.53 : 0.0;
            angles.x = side * sin(phase + lag) * effort * 0.73;
        } else if (role >= 10.0 && role < 14.0) {
            bool arm = role < 12.0;
            float lumber = sin(phase * 0.72) * effort;
            angles.x = arm ? side * lumber * 0.39 - 1.70 * strike
                           : -side * lumber * 0.67;
            if (arm) angles.z = side * (0.05 + 0.17 * strike);
        } else if (role == 14.0 || role == 15.0) {
            float flap = 0.12 + 0.83 * effort;
            angles.z = side * (0.34 + 0.66 * sin(mob_age_ticks * 0.33)) * flap;
        } else if (role >= 16.0 && role < 24.0) {
            float legPair = floor((role - 16.0) / 2.0);
            float beat = phase * 1.22 + 1.84 * legPair + 1.2 * side;
            angles.y = side * 0.34 * sin(beat) * effort;
            angles.z = side * 0.28 * max(0.0, cos(beat)) * effort;
        } else if (role == 24.0 || role == 25.0) {
            float opening = smoothstep(0.0, 1.0, mob_shulker_open);
            if (role == 24.0) {
                travel.y = opening * 0.57;
                angles.y = opening * 0.40;
            } else {
                angles.y = opening * 0.17 * sin(mob_age_ticks * 0.07);
            }
        } else if (role >= 26.0 && role <= 32.0) {
            float lag = (role - 26.0) * 0.73;
            float ripple = sin(mob_age_ticks * 0.24 - lag);
            angles.y = 0.21 * ripple;
            travel.x = 0.039 * ripple;
        }
    }

    vec3 shaped = joint + joint_rotation(p3d_Vertex.xyz - joint, angles) + travel;
    if (mob_seated > 0.5 && lower_leg) {
        vec3 knee = joint + joint_rotation(vec3(0.0, -0.70, 0.0), angles) + travel;
        shaped = knee + joint_rotation(shaped - knee, vec3(0.0, side * 2.71, 0.0));
    }
    vec4 animated_vertex = vec4(shaped, p3d_Vertex.w);
    gl_Position = p3d_ModelViewProjectionMatrix * animated_vertex;
    v_local_pos = (p3d_ModelMatrix * animated_vertex).xyz - mob_light_origin;
    vec3 view_position = (p3d_ModelViewMatrix * animated_vertex).xyz;
    v_view_distance = length(view_position);
    v_color = vec4(1.0);
    v_mob_uv = p3d_MultiTexCoord0;
}
"""

_TEXTURE_CUTOUT_VERTEX_SHADER = r"""
#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelViewMatrix;
uniform mat4 p3d_ModelMatrix;
uniform vec3 mob_light_origin = vec3(0.0);
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
varying vec4 v_color;
varying vec2 v_mob_uv;
varying float v_view_distance;
varying vec3 v_local_pos;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_local_pos = (p3d_ModelMatrix * p3d_Vertex).xyz - mob_light_origin;
    vec3 view_position = (p3d_ModelViewMatrix * p3d_Vertex).xyz;
    v_view_distance = length(view_position);
    v_color = vec4(1.0);
    v_mob_uv = p3d_MultiTexCoord0;
}
"""

_MOB_TEXTURE_FRAGMENT_SHADER = r"""
#version 120
uniform sampler2D p3d_Texture0;
uniform float mob_brightness;
uniform float mob_hurt = 0.0;
uniform float mob_on_fire = 0.0;
uniform float mob_emissive_eyes = 0.0;
uniform float mob_age_ticks;
varying vec4 v_color;
varying vec2 v_mob_uv;
""" + _FOG_FRAGMENT_LIBRARY + _BLOCK_LIGHT_FRAGMENT_LIBRARY + r"""
void main() {
    vec4 texel = texture2D(p3d_Texture0, v_mob_uv);
    if (texel.a < 0.10) discard;
    vec3 source = texel.rgb * v_color.rgb;
    vec3 lit = apply_block_lights(
        source,
        apply_environment_light(source, mob_brightness)
    );
    vec3 hurt = mix(lit, vec3(1.0, 0.08, 0.08), clamp(mob_hurt, 0.0, 1.0) * 0.72);
    float fire_flicker = 0.16 + 0.05 * (
        0.5 + 0.5 * sin(mob_age_ticks * 0.9 + v_mob_uv.y * 31.0)
    );
    vec3 heated = mix(
        hurt,
        vec3(1.0, 0.24, 0.03),
        clamp(mob_on_fire, 0.0, 1.0) * fire_flicker
    );
    vec4 shaded = apply_atmosphere_fog(vec4(heated, texel.a));
    // Eye swatches stay bright when their species moves into shade.
    vec3 eye_key = mob_emissive_eyes > 2.5
                 ? vec3(1.0, 0.808, 0.396)
                 : (mob_emissive_eyes < 1.5 ? vec3(0.820, 0.647, 0.961)
                                           : vec3(0.455, 0.906, 0.808));
    float emissive_eye = step(0.5, mob_emissive_eyes)
                       * (1.0 - smoothstep(0.025, 0.15, distance(texel.rgb, eye_key)));
    gl_FragColor = mix(shaded, vec4(texel.rgb, texel.a), emissive_eye);
}
"""

_TEXTURE_CUTOUT_FRAGMENT_SHADER = r"""
#version 120
uniform sampler2D p3d_Texture0;
uniform float mob_brightness;
varying vec4 v_color;
varying vec2 v_mob_uv;
""" + _FOG_FRAGMENT_LIBRARY + _BLOCK_LIGHT_FRAGMENT_LIBRARY + r"""
void main() {
    vec4 texel = texture2D(p3d_Texture0, v_mob_uv);
    if (texel.a < 0.10) discard;
    vec3 source = texel.rgb * v_color.rgb;
    vec3 lit = apply_block_lights(
        source,
        apply_environment_light(source, mob_brightness)
    );
    gl_FragColor = apply_atmosphere_fog(vec4(lit, texel.a));
}
"""

_SKY_VERTEX_SHADER = r"""
#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
varying vec3 v_sky_direction;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    v_sky_direction = normalize(p3d_Vertex.xyz);
}
"""

_SKY_FRAGMENT_SHADER = r"""
#version 120
uniform vec4 sky_zenith_color;
uniform vec4 sky_horizon_color;
uniform vec4 sky_sunrise_color;
uniform vec3 sky_sun_direction;
uniform vec3 sky_sun_tangent;
uniform float sky_star_rotation;
uniform float sky_star_brightness;
uniform float atmosphere_underwater = 0.0;
uniform vec4 atmosphere_underwater_fog_color = vec4(0.055, 0.224, 0.306, 1.0);
varying vec3 v_sky_direction;

void main() {
    vec3 n = normalize(v_sky_direction);
    vec3 sun = normalize(sky_sun_direction);
    float elevation = smoothstep(-0.02, 0.89, n.y);
    vec3 sky = mix(sky_horizon_color.rgb, sky_zenith_color.rgb, elevation);
    float sunFacing = dot(n, sun);
    float bank = (1.0 - smoothstep(0.02, 0.4, abs(n.y)))
               * smoothstep(0.08, 0.9, sunFacing);
    sky = mix(sky, sky_sunrise_color.rgb, bank * sky_sunrise_color.a);

    // A round amber sun and a smaller dusk moon with a tilted ring.
    float sunDisc = smoothstep(0.995, 0.997, sunFacing);
    sky += vec3(0.19, 0.10, 0.045) * pow(max(sunFacing, 0.0), 35.0);
    sky = mix(sky, vec3(1.0, 0.94, 0.72), sunDisc);
    float moonFacing = max(-sunFacing, 0.0);
    float moonDisc = smoothstep(0.9988, 0.9991, moonFacing);
    vec2 plane = vec2(n.x, dot(n, sky_sun_tangent));
    float ringRadius = length(vec2(plane.x + plane.y * 0.32,
                                   (plane.y - plane.x * 0.32) * 2.8));
    float ring = 1.0 - smoothstep(0.003, 0.010, abs(ringRadius - 0.103));
    float moonMask = max(moonDisc, ring * step(0.96, moonFacing));
    sky = mix(sky, vec3(0.80, 0.85, 1.0), moonMask * sky_star_brightness);

    // Stable spherical coordinates put each star in its own sky cell.
    float longitude = atan(n.z, n.x) / 6.2831853;
    vec2 lattice = vec2((longitude + sky_star_rotation / 6.2831853) * 104.0,
                        n.y * 37.0);
    vec2 cell = floor(lattice);
    cell.x = mod(cell.x, 104.0);
    float seed = fract(sin(dot(cell, vec2(52.79, 17.37))) * 9281.53);
    vec2 local = fract(lattice) - vec2(0.5);
    float star = (1.0 - smoothstep(0.035, 0.095, length(local)))
               * step(0.90, seed) * smoothstep(0.03, 0.18, n.y);
    sky += sky_star_brightness * star * vec3(0.8, 0.9, 1.0);
    gl_FragColor = vec4(mix(clamp(sky, 0.0, 1.0), atmosphere_underwater_fog_color.rgb,
                            clamp(atmosphere_underwater, 0.0, 1.0)), 1.0);
}
"""

def create_atlas_shader() -> Shader:
    _install_root_shader_defaults()
    return Shader(
        language=Shader.GLSL,
        vertex=_VERTEX_SHADER,
        fragment=_OPAQUE_FRAGMENT_SHADER,
    )


def create_water_shader() -> Shader:
    _install_root_shader_defaults()
    return Shader(
        language=Shader.GLSL,
        vertex=_VERTEX_SHADER,
        fragment=_WATER_FRAGMENT_SHADER,
    )


def create_glass_shader() -> Shader:
    """Native atlas alpha for translucent solid blocks such as stained glass."""
    _install_root_shader_defaults()
    return Shader(
        language=Shader.GLSL,
        vertex=_VERTEX_SHADER,
        fragment=_GLASS_FRAGMENT_SHADER,
    )


def create_mob_shader() -> Shader:
    """Nearest-sampled character shader with rigid part animation."""

    _install_root_shader_defaults(mob=True)
    return Shader(
        language=Shader.GLSL,
        vertex=_MOB_TEXTURE_VERTEX_SHADER,
        fragment=_MOB_TEXTURE_FRAGMENT_SHADER,
    )


def create_texture_cutout_shader() -> Shader:
    """Nearest-sampled textured shader with shared light and atmosphere."""

    _install_root_shader_defaults()
    return Shader(
        language=Shader.GLSL,
        vertex=_TEXTURE_CUTOUT_VERTEX_SHADER,
        fragment=_TEXTURE_CUTOUT_FRAGMENT_SHADER,
    )


def create_arrow_shader() -> Shader:
    """Backward-compatible cutout shader factory for the shared arrow mesh."""

    return create_texture_cutout_shader()


def create_vertex_color_shader() -> Shader:
    """Backward-compatible untextured shader for older integrations."""

    _install_root_shader_defaults(mob=True)
    return Shader(
        language=Shader.GLSL,
        vertex=_VERTEX_COLOR_SHADER,
        fragment=_VERTEX_COLOR_FRAGMENT,
    )


def create_sky_shader() -> Shader:
    """Sky gradient with an amber sun and a ringed moon."""

    _install_root_shader_defaults(sky=True)
    return Shader(
        language=Shader.GLSL,
        vertex=_SKY_VERTEX_SHADER,
        fragment=_SKY_FRAGMENT_SHADER,
    )
