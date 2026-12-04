"""A fresh practice deck for the browser's dedicated Elytra flight page."""

from pathlib import Path

from block_types import GOLD_BLOCK, SPRUCE_PLANKS, STONE_BRICKS
from loot import ItemStack
from savegame import save_edits


LAUNCH_POSITION = (8.5, 104.01, 4.0)


def prepare_launch_world(directory: Path) -> Path:
    """Write the launch deck before the ordinary chunk generator reads its edits."""
    from elytra_test_overlook import overlook_blocks

    edits = overlook_blocks()
    for x in range(6, 11):
        for z in range(1, 5):
            material = SPRUCE_PLANKS
            if x in (6, 10):
                material = STONE_BRICKS
            elif z == 4:
                material = GOLD_BLOCK
            edits[(x, 103, z)] = (material, 0)
    path = directory / "world_edits.vxe"
    save_edits(path, edits)
    return path


def start_flight_test(player, inventory, world, mobs) -> None:
    from ursina import Entity, camera
    from elytra_test_overlook import add_overlook_entities

    def equip_for_launch():
        inventory.click_equipment("chest", ItemStack("elytra"))
        player.rotation_y = 0.0
        player.pitch = camera.rotation_x = 12.0

    equip_for_launch()
    respawn_revision = player.respawn_revision
    populated = False

    def update():
        nonlocal respawn_revision, populated
        if player.respawn_revision != respawn_revision:
            equip_for_launch()
            respawn_revision = player.respawn_revision
        if not populated and player.movement_ready:
            populated = add_overlook_entities(world, mobs)

    Entity(name="flight_test_overlook", update=update)
