"""Bounded native item overlays for loaded voxel item frames."""

from __future__ import annotations

from loot import ItemStack, block_id_from_item
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z
from world_objects import horizontal_facing_vector


def frame_item_position(position: tuple[int, int, int], facing: int) -> tuple[float, float, float]:
    normal = horizontal_facing_vector(facing)
    # Native frame backing ends at 1/16 block. Lift its item by 1/128.
    depth = .0625 + .0078125 - .5
    return tuple(float(position[index]) + .5 + normal[index] * depth for index in range(3))


class ItemFrameVisuals:
    MAX_VISIBLE = 128

    def __init__(self) -> None:
        self._chunks: dict[tuple[int, int], tuple[object, tuple[tuple[int, int, int], ...]]] = {}
        self._entities: dict[tuple[int, int, int], tuple[object, object]] = {}
        self._dimension: str | None = None
        self._elapsed = .25

    def invalidate(self) -> None:
        self._elapsed = .25

    def clear(self) -> None:
        from ursina import destroy
        for entity, _signature in self._entities.values():
            destroy(entity)
        self._entities.clear()
        self._chunks.clear()

    def update(self, controller: object, dt: float) -> None:
        from ursina import Entity, color, destroy
        from item_visuals import BLOCK_ITEM_SPRITE_KEYS, assign_item_model, configure_item_shader, make_block_item_mesh

        world = controller.world
        dimension = str(world.dimension)
        if self._dimension != dimension:
            self.clear()
            self._dimension = dimension
            self._elapsed = .25
        self._elapsed += max(0.0, float(dt))
        if self._elapsed < .25:
            return
        self._elapsed = 0.0
        chunks = getattr(world, "chunks", {})
        self._chunks = {key: value for key, value in self._chunks.items() if key in chunks}
        for coord, chunk in chunks.items():
            data = getattr(chunk, "blocks", None)
            if not isinstance(data, (bytes, bytearray)):
                continue
            signature = (id(chunk), int(getattr(chunk, "revision", 0)))
            cached = self._chunks.get(coord)
            if cached is not None and cached[0] == signature:
                continue
            positions = []
            for block_id in (132, 133):
                marker = bytes((block_id,))
                offset = data.find(marker)
                while offset >= 0:
                    local_x, rest = divmod(offset, CHUNK_SIZE_Z * CHUNK_HEIGHT)
                    local_z, y = divmod(rest, CHUNK_HEIGHT)
                    positions.append((coord[0] * CHUNK_SIZE_X + local_x, y, coord[1] * CHUNK_SIZE_Z + local_z))
                    offset = data.find(marker, offset + 1)
            self._chunks[coord] = signature, tuple(positions)
        player = controller.player
        candidates = []
        for _signature, positions in self._chunks.values():
            for position in positions:
                distance = sum((float(getattr(player, axis)) - position[index]) ** 2
                               for index, axis in enumerate(("x", "y", "z")))
                if distance <= 64.0 ** 2:
                    candidates.append((distance, position))
        kept = set()
        for _distance, position in sorted(candidates)[:self.MAX_VISIBLE]:
            block_id = int(world.get_block(*position))
            if block_id not in (132, 133):
                continue
            state = controller._station_store().get((dimension, *position))
            stack = getattr(state, "item", None)
            if state is None and block_id == 133:
                stack = ItemStack("elytra")
            if stack is None:
                continue
            facing = int(world.get_rotation(*position)) & 3
            rotation = int(getattr(state, "rotation", 0)) & 7
            signature = (stack, facing, rotation)
            kept.add(position)
            current = self._entities.get(position)
            if current is not None and current[1] == signature:
                continue
            if current is not None:
                destroy(current[0])
            block_item = block_id_from_item(stack.item)
            texture = controller._item_texture(stack.item, block_item)
            model: object = "quad"
            scale = .5
            if block_item is not None and block_item not in BLOCK_ITEM_SPRITE_KEYS:
                model = make_block_item_mesh(block_item)
                texture = controller._item_texture("__block_atlas__")
                scale = .30
            entity = Entity(name="item_frame_contents", model=None, texture=texture,
                            position=frame_item_position(position, facing),
                            rotation=(0, facing * 90, -rotation * 45), scale=scale,
                            collider=None, double_sided=True, color=color.white)
            assign_item_model(entity, model)
            configure_item_shader(entity, texture, brightness=float(getattr(world, "world_brightness", 1.0)))
            self._entities[position] = entity, signature
        for position in tuple(self._entities):
            if position not in kept:
                destroy(self._entities.pop(position)[0])
