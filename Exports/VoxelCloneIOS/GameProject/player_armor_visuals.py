"""Layer equipment sprites over the adventurer in the inventory preview."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from ursina import Texture, color

from gear_meshes import ARMOR_PATCH
from loot import ITEM_DEFINITIONS
from settings import ARMOR_LAYER_PATHS, ELYTRA_TEXTURE_PATH


LEATHER_ARMOR_COLOR = (160, 101, 64, 255)
WHITE_ARMOR_COLOR = (255, 255, 255, 255)


def armor_item_for_slot(stack: object | None, slot: str) -> str | None:
    """Return only a real, unbroken armor item equipped in its own slot."""

    key = getattr(stack, "item", None)
    definition = ITEM_DEFINITIONS.get(key)
    if definition is None or not definition.armor_slot or definition.armor_slot != slot:
        return None
    if int(getattr(stack, "count", 1)) <= 0:
        return None
    if int(getattr(stack, "damage", 0)) >= definition.max_durability:
        return None
    return key


def armor_texture_layers(item: str | None) -> tuple[tuple[str, tuple[int, ...]], ...]:
    """Resolve the material sheet and the separate stitching on leather pieces."""

    definition = ITEM_DEFINITIONS.get(item)
    if definition is None or not definition.armor_slot:
        return ()
    material = str(item).split("_", 1)[0]
    layer = 2 if definition.armor_slot == "legs" else 1
    key = f"{material}_layer_{layer}"
    if key not in ARMOR_LAYER_PATHS:
        return ()
    if material == "leather":
        return ((key, LEATHER_ARMOR_COLOR), (f"{key}_overlay", WHITE_ARMOR_COLOR))
    return ((key, WHITE_ARMOR_COLOR),)


def armor_texture_region(source: tuple[int, int, int, int], *, mirror: bool = False):
    """Convert top-left armor pixels to a cropped Panda texture region."""

    left, top, width, height = source
    return (
        ((-width if mirror else width) / 64, height / 32),
        ((left + width if mirror else left) / 64, (32 - top - height) / 32),
    )


@dataclass(frozen=True, slots=True)
class ArmorPreviewPart:
    name: str
    armor_slot: str
    source: tuple[int, int, int, int]
    target: tuple[float, float, float, float]
    mirror: bool = False
    depth: float = 0.025


# Pixel-space overlay positions are fitted to the inventory preview in ui.py.
ARMOR_PREVIEW_PARTS = (
    ArmorPreviewPart("helmet", "head", ARMOR_PATCH["helmet"], (40.5, 8, 20, 15)),
    ArmorPreviewPart("waist", "legs", ARMOR_PATCH["waist"], (41.5, 44, 18, 8), depth=.03),
    ArmorPreviewPart("right_leggings", "legs", ARMOR_PATCH["leg"], (41.5, 49, 10, 25), depth=.03),
    ArmorPreviewPart("left_leggings", "legs", ARMOR_PATCH["leg"], (49.5, 49, 10, 25), True, .03),
    ArmorPreviewPart("chestplate", "chest", ARMOR_PATCH["chestplate"], (40.5, 24, 20, 26)),
    ArmorPreviewPart("right_sleeve", "chest", ARMOR_PATCH["sleeve"], (32.5, 25, 12, 14)),
    ArmorPreviewPart("left_sleeve", "chest", ARMOR_PATCH["sleeve"], (56.5, 25, 12, 14), True),
    ArmorPreviewPart("right_boot", "feet", ARMOR_PATCH["boot"], (41.5, 62, 10, 13), depth=.02),
    ArmorPreviewPart("left_boot", "feet", ARMOR_PATCH["boot"], (49.5, 62, 10, 13), True, .02),
)


class PlayerArmorPreview:
    """Fixed, reusable alpha overlays; equipment changes never recreate nodes."""

    def __init__(self, entity_type, *, parent, pixel_scale: float, rect_center) -> None:
        self.parts = []
        self.elytra_parts = []
        self._textures: dict[str, object | None] = {}
        self._equipment: dict[str, object] = {}
        self._visible = False
        for spec in ARMOR_PREVIEW_PARTS:
            left, top, width, height = spec.target
            for index in range(2):
                entity = entity_type(
                    parent=parent,
                    name=f"inventory_player_armor_{spec.name}_{index}",
                    model="quad", collider=None, texture=None,
                    position=(*rect_center(left, top, width, height), spec.depth - index * .001),
                    scale=(width * pixel_scale, height * pixel_scale),
                    color=color.white, enabled=False,
                )
                entity.armor_texture_region = armor_texture_region(spec.source, mirror=spec.mirror)
                entity.armor_slot = spec.armor_slot
                entity.armor_layer_index = index
                entity.equipment_item = None
                entity.armor_texture_key = None
                entity.set_transparency(True)
                self.parts.append(entity)

        # Mirror one original wing image behind the two shoulders.
        for side, left, mirror, tilt in (("right", 26.5, False, -12), ("left", 62.5, True, 12)):
            entity = entity_type(
                parent=parent, name=f"inventory_player_elytra_{side}",
                model="quad", collider=None, texture=None,
                position=(*rect_center(left, 23, 12, 42), .065),
                scale=(12 * pixel_scale, 42 * pixel_scale),
                rotation_z=tilt, color=color.white, enabled=False,
            )
            entity.armor_texture_region = armor_texture_region((0, 0, 64, 32), mirror=mirror)
            entity.equipment_item = None
            entity.armor_texture_key = "elytra"
            entity.set_transparency(True)
            self.elytra_parts.append(entity)

    def sync(self, equipment: Mapping[str, object | None], *, visible: bool | None = None) -> None:
        self._equipment = dict(equipment)
        if visible is not None:
            self._visible = bool(visible)
        elytra_worn = armor_item_for_slot(self._equipment.get("chest"), "chest") == "elytra"
        if elytra_worn and "elytra" not in self._textures:
            path = Path(ELYTRA_TEXTURE_PATH)
            if path.is_file():
                self._textures["elytra"] = Texture(str(path), filtering="nearest")
        for entity in self.elytra_parts:
            entity.equipment_item = "elytra" if elytra_worn else None
            entity.texture = self._textures.get("elytra") if elytra_worn else None
            entity.texture_scale, entity.texture_offset = entity.armor_texture_region
            entity.enabled = self._visible and elytra_worn and entity.texture is not None
        for entity in self.parts:
            item = armor_item_for_slot(self._equipment.get(entity.armor_slot), entity.armor_slot)
            layers = armor_texture_layers(item)
            index = entity.armor_layer_index
            entity.equipment_item = item
            if index >= len(layers):
                entity.armor_texture_key = None
                entity.texture = None
                entity.enabled = False
                continue
            key, tint = layers[index]
            if key not in self._textures:
                path = Path(ARMOR_LAYER_PATHS[key])
                self._textures[key] = Texture(str(path), filtering="nearest") if path.is_file() else None
            entity.armor_texture_key = key
            entity.texture = self._textures[key]
            # Ursina ignores texture_scale while texture=None, so bind the
            # crop after each texture assignment (including an unequip/load).
            entity.texture_scale, entity.texture_offset = entity.armor_texture_region
            entity.color = color.rgba32(*tint)
            entity.enabled = self._visible and entity.texture is not None

    def set_visible(self, visible: bool) -> None:
        self.sync(self._equipment, visible=visible)
