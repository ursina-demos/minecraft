"""Two small exhibits beside the flight-test deck's clear launch lane."""

from block_types import AIR, FIRE, NETHERRACK, STONE_BRICKS, VILLAGE_IRON_BARS


_ENDERMAN_FEET = (4.5, 104.01, 11.5)
_FIRE_CELL = (12, 104, 11)


def overlook_blocks():
    """Return ordinary world-save edits for the two freestanding plinths."""
    edits = {}
    for center, radius in ((4, 2), (12, 1)):
        for x in range(center - radius, center + radius + 1):
            for z in range(11 - radius, 12 + radius):
                edits[x, 103, z] = (STONE_BRICKS, 0)

    # The slender screen keeps the real mob in view and prevents gaze aggro.
    for x in range(2, 7):
        for z in range(9, 14):
            side = x in (2, 6)
            block = (VILLAGE_IRON_BARS, int(side)) if side or z in (9, 13) else (AIR, 0)
            for y in range(104, 107):
                edits[x, y, z] = block
    edits[12, 103, 11] = (NETHERRACK, 0)
    edits[_FIRE_CELL] = (AIR, 0)
    return edits


def add_overlook_entities(world, mobs):
    """Populate a loaded test world once. Return False while it is loading."""
    if getattr(world, "_elytra_overlook_populated", False):
        return True
    x, _, z = _ENDERMAN_FEET
    if not world.is_ready_for_player(x, z):
        return False
    if world.get_block(*_FIRE_CELL) != FIRE and not world.ignite_fire(_FIRE_CELL):
        return False
    enderman = mobs._spawn_runtime_mob("enderman", _ENDERMAN_FEET, yaw=152.0)
    if enderman is None:
        return False
    world._elytra_overlook_populated = True
    return True
