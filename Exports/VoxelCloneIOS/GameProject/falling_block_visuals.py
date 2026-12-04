"""Small texture-preserving Ursina adapter for continuous sand/gravel bodies."""
from __future__ import annotations

from pathlib import Path

from ursina import Entity, Texture, color, destroy, scene
from block_types import GRAVEL, SAND
from settings import TEXTURE_DIR, CHUNK_SIZE_X, CHUNK_SIZE_Z
from render_shaders import create_texture_cutout_shader


class FallingBlockVisualController:
    def __init__(self, *, parent=None, world=None):
        self.world = world
        self._shader = create_texture_cutout_shader()
        self.root = Entity(parent=scene if parent is None else parent,
                           name="falling_blocks", model=None, collider=None)
        self.bodies: dict[int, Entity] = {}
        self._textures = {
            SAND: Texture(str(Path(TEXTURE_DIR) / "tiles" / "sand.png"), filtering="nearest"),
            GRAVEL: Texture(str(Path(TEXTURE_DIR) / "tiles" / "gravel.png"), filtering="nearest"),
        }

    def update(self, blocks):
        active = set()
        for body in blocks:
            active.add(body.entity_id)
            entity = self.bodies.get(body.entity_id)
            if entity is None:
                entity = self.bodies[body.entity_id] = Entity(
                    parent=self.root, name=f"falling_{body.block_id}_{body.entity_id}",
                    model="cube", texture=self._textures[body.block_id], shader=self._shader,
                    color=color.white, scale=0.98, collider=None)
            entity.position = body.position
            entity.set_shader_input("mob_brightness", float(getattr(self.world, "_world_brightness", 1.0)))
            query = getattr(self.world, "block_light_snapshot_at", None)
            if callable(query):
                snapshot = query(body.position)
                if getattr(entity, "_falling_light_snapshot", None) != snapshot:
                    entity.set_shader_input("mob_light_origin", (
                        float(snapshot.chunk_x * CHUNK_SIZE_X), 0.0,
                        float(snapshot.chunk_z * CHUNK_SIZE_Z)))
                    for name, value in snapshot.shader_uniforms().items():
                        entity.set_shader_input(name, value)
                    entity._falling_light_snapshot = snapshot
        for key in tuple(self.bodies):
            if key not in active:
                entity = self.bodies.pop(key)
                entity.enabled = False
                entity.model = None
                destroy(entity)

    def clear(self):
        self.update(())

    def destroy(self):
        self.clear()
        self.root.enabled = False
        destroy(self.root)
