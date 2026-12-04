"""Chunk rendering plus a tiny immediate overlay for dirty voxel faces."""

from __future__ import annotations

import math
from array import array
import sys
from collections.abc import Iterable
from typing import Any, Generator

from panda3d.core import Texture as PandaTexture
from panda3d.core import TransparencyAttrib
from ursina import Entity, Mesh, Texture, application, destroy, scene

from block_lighting import ChunkLightSnapshot, MAX_SHADER_BLOCK_LIGHTS
from block_types import RENDER_GLASS, RENDER_WATER
from face_material_map import FACE_MAP_CAPACITY, FACE_MAP_HEIGHT, FACE_MAP_WIDTH
from greedy_mesher import ChunkMesh, MeshBuffers
from settings import (
    CHUNK_SIZE_X,
    CHUNK_SIZE_Z,
    FINAL_MESH_QUADS_PER_UPLOAD,
    MAX_FINAL_MESH_GEOMS_PER_GROUP,
    WATER_ALPHA,
)


class ChunkRenderer:
    """Own the stable greedy mesh and an optional non-greedy dirty preview."""

    def __init__(
        self,
        chunk_x: int,
        chunk_z: int,
        atlas_texture: Texture,
        opaque_shader: Any,
        water_shader: Any,
        glass_shader: Any = None,
    ) -> None:
        self.chunk_x = int(chunk_x)
        self.chunk_z = int(chunk_z)
        self.atlas_texture = atlas_texture
        self.opaque_shader = opaque_shader
        self.water_shader = water_shader
        self.glass_shader = glass_shader

        self.entities: dict[int, Entity] = {}
        self.preview_entities: dict[int, Entity] = {}
        self._staging_entities: dict[int, Entity] = {}
        self._staging_models: dict[int, Mesh] = {}
        self.face_material_texture: PandaTexture | None = None
        self.preview_face_material_texture: PandaTexture | None = None
        self._staging_face_material_texture: PandaTexture | None = None
        self.base_face_materials: array = array("H")
        self._masked_face_materials: array | None = None
        self._replace_in_progress = False
        self._staging_progressive = False
        self.world_brightness = 1.0
        self.block_light_snapshot = ChunkLightSnapshot(
            self.chunk_x,
            self.chunk_z,
            (),
            MAX_SHADER_BLOCK_LIGHTS,
        )

        self._prepared_objects: Any | None = None
        try:
            base = application.base
            window = getattr(base, "win", None)
            gsg = window.get_gsg() if window is not None else None
            if gsg is not None:
                self._prepared_objects = gsg.get_prepared_objects()
        except Exception:
            # Headless tests and unusual Ursina backends can prepare lazily.
            self._prepared_objects = None

        self.base_triangle_count = 0
        self.preview_triangle_count = 0
        self.triangle_count = 0
        self.visible = True
        self.dirty_preview_active = False

    @property
    def origin(self) -> tuple[int, int, int]:
        return self.chunk_x * CHUNK_SIZE_X, 0, self.chunk_z * CHUNK_SIZE_Z

    @staticmethod
    def _make_mesh(buffers: MeshBuffers) -> Mesh:
        if not buffers.has_geometry:
            raise ValueError("Cannot create a Panda mesh from empty buffers")
        mesh = Mesh(
            triangles=buffers.triangles,
            mode="triangle",
            static=True,
            vertex_buffer=buffers.vertex_buffer,
            vertex_buffer_length=buffers.vertex_count,
            vertex_buffer_format=buffers.vertex_format,
        )
        # Mesh.generate() copied the packed arrays into Panda3D.  Drop both the
        # source buffers and Ursina's references so rendered chunks retain only
        # their compact GeomVertexData.
        del buffers.vertex_buffer[:]
        del buffers.triangles[:]
        mesh.triangles = []
        mesh.vertex_buffer = None
        return mesh

    @staticmethod
    def _make_glass_mesh(buffers: MeshBuffers) -> Mesh:
        """Keep one sortable Geom per face, sharing the packed vertex buffer.

        Panda's transparent bin sorts Geoms, not triangles inside a Geom.
        Putting every window of a chunk in one Geom gives a fixed, incorrect
        blend order as the player walks around or between those windows.
        """
        from panda3d.core import Geom, GeomTriangles

        indices = array("I", buffers.triangles)
        mesh = ChunkRenderer._make_mesh(buffers)
        vertices = mesh.geom.getVertexData()
        mesh.geomNode.removeAllGeoms()
        for start in range(0, len(indices), 6):
            triangles = GeomTriangles(Geom.UH_static)
            triangles.addVertices(*indices[start:start + 3])
            triangles.addVertices(*indices[start + 3:start + 6])
            triangles.closePrimitive()
            face = Geom(vertices)
            face.addPrimitive(triangles)
            mesh.geomNode.addGeom(face)
        mesh.geom = mesh.geomNode.modifyGeom(0)
        return mesh

    def _make_group_mesh(self, buffers: MeshBuffers, render_group: int) -> Mesh:
        return (self._make_glass_mesh(buffers) if render_group == RENDER_GLASS
                else self._make_mesh(buffers))

    def _prepare_texture(self, texture: PandaTexture) -> None:
        if self._prepared_objects is None:
            return
        try:
            texture.prepare(self._prepared_objects)
        except Exception:
            pass

    def _prepare_mesh(self, mesh: Mesh) -> None:
        if self._prepared_objects is None:
            return
        try:
            for index in range(mesh.geomNode.getNumGeoms()):
                mesh.geomNode.modifyGeom(index).prepare(self._prepared_objects)
        except Exception:
            pass

    @staticmethod
    def _create_face_material_texture(name: str) -> PandaTexture:
        texture = PandaTexture(name)
        # Panda's WebGL backend uploads F_rg with the invalid unsized GL_RG
        # internal format. F_rgba8 selects supported RGBA8; R/G still carry the
        # exact low/high material bytes used by the existing terrain shader.
        texture.setup_2d_texture(
            FACE_MAP_WIDTH,
            FACE_MAP_HEIGHT,
            PandaTexture.T_unsigned_byte,
            PandaTexture.F_rgba8,
        )
        texture.set_compression(PandaTexture.CM_off)
        texture.set_minfilter(PandaTexture.FT_nearest)
        texture.set_magfilter(PandaTexture.FT_nearest)
        texture.set_wrap_u(PandaTexture.WM_clamp)
        texture.set_wrap_v(PandaTexture.WM_clamp)
        # It is generated data with no backing file; retain a RAM copy so Panda
        # can restore it after context loss or graphics re-prepare.
        texture.set_keep_ram_image(True)
        return texture

    @staticmethod
    def _face_material_buffer(
        face_materials: bytes | bytearray | array,
    ) -> array:
        if (
            isinstance(face_materials, array)
            and face_materials.typecode == "H"
            and face_materials.itemsize == 2
        ):
            return face_materials
        # Retain compatibility with callers that still provide an old byte
        # buffer: every byte was one material value, not half of a ushort.
        return array("H", face_materials)

    @staticmethod
    def _upload_face_material_image(texture: PandaTexture, face_materials) -> None:
        values = ChunkRenderer._face_material_buffer(face_materials)
        if sys.byteorder != "little":
            values = array("H", values)
            values.byteswap()
        raw = values.tobytes()
        # Panda's native four-channel RAM order is BGRA. Slice assignment keeps
        # packing in C and avoids one Python iteration per possible voxel face.
        packed = bytearray(len(values) * 4)
        packed[1::4] = raw[1::2]
        packed[2::4] = raw[0::2]
        packed[3::4] = b"\xff" * len(values)
        texture.set_ram_image(packed)

    def _upload_face_materials(
        self,
        face_materials: bytes | bytearray | array,
        *,
        preview: bool,
    ) -> PandaTexture:
        if len(face_materials) != FACE_MAP_CAPACITY:
            raise ValueError("Invalid face-material map texel count")

        if preview:
            texture = self.preview_face_material_texture
            if texture is None:
                texture = self._create_face_material_texture(
                    f"chunk_dirty_face_materials_{self.chunk_x}_{self.chunk_z}"
                )
                self.preview_face_material_texture = texture
        else:
            texture = self.face_material_texture
            if texture is None:
                texture = self._create_face_material_texture(
                    f"chunk_face_materials_{self.chunk_x}_{self.chunk_z}"
                )
                self.face_material_texture = texture

        # Panda copies any buffer-protocol object into its RAM image, so an
        # intermediate Python bytes allocation is unnecessary.
        self._upload_face_material_image(texture, face_materials)
        return texture

    def _configure_entity(
        self,
        entity: Entity,
        render_group: int,
        face_material_texture: PandaTexture,
        *,
        preview: bool,
    ) -> None:
        set_two_sided = getattr(entity, "set_two_sided", None)
        if not callable(set_two_sided):
            set_two_sided = getattr(entity, "setTwoSided", None)
        if render_group == RENDER_GLASS:
            if self.glass_shader is None:
                from render_shaders import create_glass_shader
                self.glass_shader = create_glass_shader()
            entity.shader = self.glass_shader
            # Ursina assigns M_dual on a procedural model during attachment.
            # Clear that descendant override so these Geoms inherit M_alpha.
            model = getattr(entity, "model", None)
            clear_model_transparency = getattr(model, "clear_transparency", None)
            if callable(clear_model_transparency):
                clear_model_transparency()
            entity.set_transparency(TransparencyAttrib.M_alpha)
            entity.set_depth_write(False)
            entity.set_depth_test(True)
            # Use the same depth-sorted bin as water. A fixed later glass
            # layer would incorrectly cover water or other glass behind it.
            entity.set_bin("transparent", 21 if preview else 20)
            # Cubes/panes emit both outward sides. Backface culling avoids
            # applying the same window's source alpha a second time.
            if callable(set_two_sided):
                set_two_sided(False)
        elif render_group == RENDER_WATER:
            entity.shader = self.water_shader
            entity.set_shader_input("water_alpha", float(WATER_ALPHA))
            entity.set_transparency(TransparencyAttrib.M_alpha)
            entity.set_depth_write(False)
            entity.set_bin("transparent", 21 if preview else 20)
            # Greedy water surfaces are normally emitted with only the exposed
            # outward winding.  Disable culling for this group so the top face
            # remains visible when the camera crosses underneath it.
            if callable(set_two_sided):
                set_two_sided(True)
        else:
            entity.shader = self.opaque_shader
            entity.clear_transparency()
            entity.set_depth_write(True)
            entity.set_bin("opaque", 1 if preview else 0)
            if callable(set_two_sided):
                set_two_sided(False)

        entity.set_shader_input("face_material_map", face_material_texture)
        entity.set_shader_input("world_brightness", float(self.world_brightness))
        self._apply_block_light_inputs(entity)
        entity.collider = None
        entity.enabled = self.visible


    def set_world_brightness(self, value: float) -> None:
        """Update the shared day/night multiplier on every live chunk entity."""

        self.world_brightness = max(0.18, min(1.15, float(value)))
        for group in (self.entities, self.preview_entities, self._staging_entities):
            for entity in group.values():
                entity.set_shader_input("world_brightness", self.world_brightness)

    def _apply_block_light_inputs(self, entity: Entity) -> None:
        """Bind a fixed, zero-padded local-light payload to one chunk entity."""

        snapshot = getattr(self, "block_light_snapshot", None)
        if snapshot is None:
            snapshot = ChunkLightSnapshot(
                int(getattr(self, "chunk_x", 0)),
                int(getattr(self, "chunk_z", 0)),
                (),
                MAX_SHADER_BLOCK_LIGHTS,
            )
            self.block_light_snapshot = snapshot
        for name, value in snapshot.shader_uniforms().items():
            entity.set_shader_input(name, value)

    def set_block_lights(self, snapshot: ChunkLightSnapshot) -> None:
        """Replace this chunk's bounded local-light snapshot immediately."""

        if not isinstance(snapshot, ChunkLightSnapshot):
            raise TypeError("snapshot must be a ChunkLightSnapshot")
        if (snapshot.chunk_x, snapshot.chunk_z) != (self.chunk_x, self.chunk_z):
            raise ValueError("Block-light snapshot belongs to a different chunk")
        self.block_light_snapshot = snapshot
        for group in (self.entities, self.preview_entities, self._staging_entities):
            for entity in group.values():
                self._apply_block_light_inputs(entity)

    def _destroy_entities(self, entities: dict[int, Entity]) -> None:
        for entity in entities.values():
            entity.enabled = False
            entity.model = None
            try:
                entity.clear_shader_input("face_material_map")
            except Exception:
                pass
            for name in self.block_light_snapshot.shader_uniforms():
                try:
                    entity.clear_shader_input(name)
                except Exception:
                    pass
            destroy(entity)
        entities.clear()

    def _replace_entities(
        self,
        entities: dict[int, Entity],
        mesh_data: ChunkMesh,
        face_material_texture: PandaTexture,
        *,
        preview: bool,
    ) -> int:
        live_groups: set[int] = set()
        triangle_count = 0
        prefix = "chunk_dirty" if preview else "chunk"

        for render_group, buffers in mesh_data.items():
            if not buffers.has_geometry:
                continue
            live_groups.add(render_group)
            triangle_count += buffers.triangle_count
            mesh = self._make_group_mesh(buffers, render_group)
            entity = entities.get(render_group)
            if entity is None:
                entity = Entity(
                    parent=scene,
                    name=(
                        f"{prefix}_{self.chunk_x}_{self.chunk_z}_{render_group}"
                    ),
                    position=self.origin,
                    model=mesh,
                    texture=self.atlas_texture,
                    collider=None,
                )
                entities[render_group] = entity
            else:
                # Explicitly remove the old GeomNode before replacement.
                entity.model = None
                entity.model = mesh

            self._configure_entity(
                entity,
                render_group,
                face_material_texture,
                preview=preview,
            )

        for render_group in tuple(entities):
            if render_group in live_groups:
                continue
            entity = entities.pop(render_group)
            entity.enabled = False
            entity.model = None
            try:
                entity.clear_shader_input("face_material_map")
            except Exception:
                pass
            destroy(entity)

        return triangle_count

    @property
    def replace_in_progress(self) -> bool:
        return self._replace_in_progress

    def replace_job(
        self,
        mesh_data: ChunkMesh,
        *,
        max_quads_per_step: int = FINAL_MESH_QUADS_PER_UPLOAD,
        max_geoms_per_group: int = MAX_FINAL_MESH_GEOMS_PER_GROUP,
        progressive: bool = True,
    ) -> Generator[None, None, None]:
        """Prepare a real greedy mesh over several frames, then commit it.

        First-time chunks may expose each completed real Geom immediately.  A
        rebuild keeps the old stable mesh and dirty preview untouched while a
        separate texture and disabled Entities are prepared.  Only the final
        generator step swaps the complete staged result atomically.
        """

        quad_limit = int(max_quads_per_step)
        geom_limit = int(max_geoms_per_group)
        if quad_limit < 1 or geom_limit < 1:
            raise ValueError("Mesh upload batch limits must be positive")

        self.cancel_staged_replace()
        self._replace_in_progress = True
        committed = False
        expose_progressively = bool(
            progressive and not self.entities and not self.dirty_preview_active
        )
        self._staging_progressive = expose_progressively
        face_materials = self._face_material_buffer(mesh_data.face_materials)
        triangle_count = 0

        try:
            has_geometry = any(
                buffers.has_geometry for buffers in mesh_data.values()
            )
            if has_geometry:
                texture = self._create_face_material_texture(
                    f"chunk_staging_face_materials_{self.chunk_x}_{self.chunk_z}"
                )
                self._upload_face_material_image(texture, face_materials)
                self._prepare_texture(texture)
                self._staging_face_material_texture = texture
            # Texture allocation/upload is its own bounded frame stage.
            yield

            for render_group, buffers in sorted(mesh_data.items()):
                if not buffers.has_geometry:
                    continue
                # Keep permanent draw calls bounded.  Normal chunks use the
                # configured small batch, while pathological meshes grow the
                # batch just enough to remain under the Geom cap.
                batch_quads = max(
                    quad_limit,
                    math.ceil(buffers.quad_count / geom_limit),
                )
                while buffers.has_geometry:
                    batch = buffers.pop_quad_batch(batch_quads)
                    triangle_count += batch.triangle_count
                    mesh = self._make_group_mesh(batch, render_group)
                    self._prepare_mesh(mesh)

                    entity = self._staging_entities.get(render_group)
                    if entity is None:
                        entity = Entity(
                            parent=scene,
                            name=(
                                f"chunk_loading_{self.chunk_x}_{self.chunk_z}_"
                                f"{render_group}"
                            ),
                            position=self.origin,
                            model=mesh,
                            texture=self.atlas_texture,
                            collider=None,
                        )
                        self._staging_entities[render_group] = entity
                        self._staging_models[render_group] = mesh
                        assert self._staging_face_material_texture is not None
                        self._configure_entity(
                            entity,
                            render_group,
                            self._staging_face_material_texture,
                            preview=False,
                        )
                        entity.enabled = expose_progressively and self.visible
                    else:
                        # One Entity per render class, even when it receives
                        # several staged Geoms.  This avoids Entity/shader-state
                        # explosion while preserving the upload batch boundary.
                        container = self._staging_models[render_group]
                        for index in range(mesh.geomNode.getNumGeoms()):
                            container.geomNode.addGeom(mesh.geomNode.modifyGeom(index))
                        mesh.geomNode.removeAllGeoms()
                        mesh.remove_node()
                    # Panda was asked to preload this exact Geom for the next
                    # frame before the scheduler advances to another batch.
                    yield

            old_entities = self.entities
            new_entities = self._staging_entities
            for render_group, entity in new_entities.items():
                entity.name = (
                    f"chunk_{self.chunk_x}_{self.chunk_z}_{render_group}"
                )
                entity.enabled = self.visible

            self.entities = new_entities
            self._staging_entities = {}
            self._staging_models = {}
            self.face_material_texture = self._staging_face_material_texture
            self._staging_face_material_texture = None
            # The finished job relinquishes ownership, so no second 51-KiB
            # Python copy is needed here.
            self.base_face_materials = face_materials
            self._masked_face_materials = None
            self.base_triangle_count = triangle_count
            self.triangle_count = triangle_count
            self._replace_in_progress = False
            self._staging_progressive = False

            self._destroy_entities(self.preview_entities)
            self.preview_face_material_texture = None
            self.preview_triangle_count = 0
            self.dirty_preview_active = False
            self._destroy_entities(old_entities)
            committed = True
        finally:
            if not committed and self._replace_in_progress:
                self.cancel_staged_replace()

    def replace(self, mesh_data: ChunkMesh) -> None:
        """Synchronous compatibility wrapper around the staged replace job."""

        for _ in self.replace_job(mesh_data):
            pass

    def cancel_staged_replace(self) -> None:
        """Discard pending real geometry without touching the stable mesh."""

        self._destroy_entities(self._staging_entities)
        self._staging_models.clear()
        self._staging_face_material_texture = None
        self._replace_in_progress = False
        self._staging_progressive = False

    def show_dirty_preview(
        self,
        mesh_data: ChunkMesh,
        masked_face_indices: Iterable[int],
    ) -> None:
        """Mask stale greedy cells and overlay their exact current faces.

        The stable chunk mesh is not rebuilt here.  Its material map is copied,
        affected cells are set to zero (the shader discards them), and only the
        current one-block quads are uploaded as a second small mesh.
        """

        # Rebuild from the unmasked base on every call.  Persistent door masks
        # can disappear independently while another door/edit mask in the same
        # chunk remains; incrementally zeroing the previous copy would leave
        # released cells invisible until the next full chunk remesh.
        masked_materials = array("H", self.base_face_materials)
        self._masked_face_materials = masked_materials
        for index in masked_face_indices:
            cell = int(index)
            if not 0 <= cell < FACE_MAP_CAPACITY:
                raise IndexError("Dirty preview face index outside material map")
            masked_materials[cell] = 0

        base_texture = self._upload_face_materials(
            masked_materials,
            preview=False,
        )
        # Usually this is the same Panda texture object and only its RAM image
        # changed.  Rebinding also covers an initially empty chunk renderer.
        for entity in self.entities.values():
            entity.set_shader_input("face_material_map", base_texture)

        has_preview_geometry = any(
            buffers.has_geometry for buffers in mesh_data.values()
        )
        if has_preview_geometry:
            preview_texture = self._upload_face_materials(
                mesh_data.face_materials,
                preview=True,
            )
            self.preview_triangle_count = self._replace_entities(
                self.preview_entities,
                mesh_data,
                preview_texture,
                preview=True,
            )
        else:
            self._destroy_entities(self.preview_entities)
            self.preview_face_material_texture = None
            self.preview_triangle_count = 0

        self.dirty_preview_active = True
        self.triangle_count = self.base_triangle_count + self.preview_triangle_count

    def clear_dirty_preview(self) -> None:
        """Remove the overlay and restore the unmasked stable material map."""

        if not self.dirty_preview_active:
            return
        self._destroy_entities(self.preview_entities)
        self.preview_face_material_texture = None
        self.preview_triangle_count = 0
        self.dirty_preview_active = False
        self._masked_face_materials = None

        if self.entities:
            base_texture = self._upload_face_materials(
                self.base_face_materials,
                preview=False,
            )
            for entity in self.entities.values():
                entity.set_shader_input("face_material_map", base_texture)
        self.triangle_count = self.base_triangle_count

    def set_visible(self, visible: bool) -> None:
        self.visible = bool(visible)
        for entity in self.entities.values():
            entity.enabled = self.visible
        for entity in self.preview_entities.values():
            entity.enabled = self.visible
        for entity in self._staging_entities.values():
            # Staging rebuilds stay hidden; only a first-time progressive mesh
            # has no stable Entity to overlap with.
            if self._staging_progressive:
                entity.enabled = self.visible

    def destroy(self) -> None:
        self.cancel_staged_replace()
        self._destroy_entities(self.preview_entities)
        self._destroy_entities(self.entities)
        self.face_material_texture = None
        self.preview_face_material_texture = None
        self.base_face_materials = array("H")
        self._masked_face_materials = None
        self.base_triangle_count = 0
        self.preview_triangle_count = 0
        self.triangle_count = 0
        self.dirty_preview_active = False
