"""Adapt the complete game's GLSL sources to the bundled WebGL2 runtime.

Only source syntax changes here. Shader inputs still inherit from the scene,
actor and chunk roots, which is essential for mob animation and damage flashes.
"""

from __future__ import annotations

import builtins
import re


_DEFAULTS: dict[str, float | tuple[float, ...]] = {}
_INSTALLED = False
_UNIFORM_INITIALIZER = re.compile(
    r"^(\s*uniform\s+(?:(?:lowp|mediump|highp)\s+)?"
    r"(float|vec[234])\s+(\w+))\s*=\s*([^;]+);",
    re.MULTILINE,
)


def _literal_default(kind: str, expression: str) -> float | tuple[float, ...]:
    if kind == "float":
        return float(expression.strip())
    match = re.fullmatch(r"vec[234]\s*\(([^()]*)\)", expression.strip())
    if match is None:
        raise ValueError(f"Unsupported GLSL uniform default: {expression}")
    values = tuple(float(value.strip()) for value in match.group(1).split(","))
    count = int(kind[-1])
    if len(values) == 1:
        return values * count
    if len(values) != count:
        raise ValueError(f"Wrong GLSL vector default size: {expression}")
    return values


def convert_source(source: str | None, stage: str) -> str | None:
    """Convert the game's GLSL-120 syntax without changing its calculations."""
    if not source:
        return source
    if stage not in {"vertex", "fragment"}:
        raise ValueError("WebGL2 does not support geometry shader stages")

    def remove_initializer(match: re.Match[str]) -> str:
        declaration, kind, name, expression = match.groups()
        _DEFAULTS.setdefault(name, _literal_default(kind, expression))
        return declaration + ";"

    source = _UNIFORM_INITIALIZER.sub(remove_initializer, source)
    source = re.sub(r"^\s*#version[^\n]*\n?", "", source, flags=re.MULTILINE)
    source = re.sub(r"\battribute\b", "in", source)
    source = re.sub(r"\bvarying\b", "out" if stage == "vertex" else "in", source)
    source = re.sub(r"\btexture2DProj\b", "textureProj", source)
    source = re.sub(r"\btexture2D\b", "texture", source)
    source = re.sub(r"\btextureCube\b", "texture", source)
    # The face-map's two bytes and packed vertex materials require exact floats.
    source = re.sub(r"^\s*precision\s+\w+\s+(?:float|int)\s*;", "", source,
                    flags=re.MULTILINE)
    output = ""
    if stage == "fragment" and re.search(r"\bgl_FragColor\b", source):
        source = re.sub(r"\bgl_FragColor\b", "ios_fragment_color", source)
        output = "out vec4 ios_fragment_color;\n"
    return ("#version 300 es\nprecision highp float;\nprecision highp int;\n"
            "precision highp sampler2D;\n"
            + output + source.lstrip())


def apply_root_defaults() -> None:
    """Replace removed uniform initializers with missing inherited inputs."""
    root = getattr(builtins, "render", None)
    setter = getattr(root, "setShaderInput", None)
    getter = getattr(root, "getShaderInput", None)
    if not callable(setter) or not callable(getter):
        return
    for name, value in _DEFAULTS.items():
        if getter(name):
            continue
        if isinstance(value, tuple):
            setter(name, *value)
        else:
            setter(name, value)


def _convert_shader(shader) -> None:
    if getattr(shader, "language", None) != shader.GLSL:
        return
    if getattr(shader, "geometry", ""):
        raise ValueError("The iOS WebGL2 runtime cannot compile geometry shaders")
    shader.vertex = convert_source(shader.vertex, "vertex")
    shader.fragment = convert_source(shader.fragment, "fragment")
    apply_root_defaults()


def install() -> None:
    """Cover all feature shaders and already-created Ursina default shaders."""
    global _INSTALLED
    if _INSTALLED:
        return
    from ursina import Shader

    original_init = Shader.__init__
    original_compile = Shader.compile

    def initialize(shader, *args, **kwargs):
        original_init(shader, *args, **kwargs)
        _convert_shader(shader)

    def compile_shader(shader, *args, **kwargs):
        _convert_shader(shader)
        return original_compile(shader, *args, **kwargs)

    Shader.__init__ = initialize
    Shader.compile = compile_shader
    _INSTALLED = True
