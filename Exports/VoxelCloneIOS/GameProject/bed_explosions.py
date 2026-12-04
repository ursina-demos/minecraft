"""Immediate bed blasts using the shared, dimension-aware explosion system.

The bed itself is consumed before terrain is snapshotted for loot, so using a
Nether/End bed cannot return the bed item. Both halves are removed together or
restored before any damage, flash or sound is emitted.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from block_types import AIR, BED_FOOT_BLOCK_IDS, BED_HEAD_BLOCK_IDS
from explosives import ExplosionResult
from world_objects import horizontal_facing_vector

BED_BLAST_RADIUS = 5.0
BED_DAMAGE_RADIUS = 10.0
BED_MAX_DAMAGE = 71
_BED_IDS = BED_FOOT_BLOCK_IDS | BED_HEAD_BLOCK_IDS


@dataclass(frozen=True, slots=True)
class BedExplosionOutcome:
    exploded: bool
    reason: str
    explosion: ExplosionResult | None = None


def _write_edits(world: object, edits: tuple[tuple[int, int, int, int, int], ...]) -> None:
    setter = getattr(world, "set_blocks", None)
    if callable(setter):
        setter(edits)
    else:
        for edit in edits:
            world.set_block(*edit)


def _matches(world: object, edits: tuple[tuple[int, int, int, int, int], ...]) -> bool:
    rotation = getattr(world, "get_rotation", None)
    return all(
        int(world.get_block(x, y, z)) == block_id
        and (not callable(rotation) or int(rotation(x, y, z)) == yaw)
        for x, y, z, block_id, yaw in edits
    )


def detonate_bed(
    world: object,
    *,
    clicked: Sequence[int],
    bed_cells: Sequence[Sequence[int]],
    explosives: object | None,
    owner: object | None = None,
) -> BedExplosionOutcome:
    """Consume a live loaded bed and immediately dispatch its power-5 blast.

    The interaction owner resolves a clicked foot/head into its pair. A single
    legacy/orphaned half may be consumed, but an unloaded counterpart or stale
    non-bed target never causes a partial deletion or a free explosion.
    """

    dimension = str(getattr(world, "dimension", "overworld"))
    if dimension not in ("nether", "end"):
        return BedExplosionOutcome(False, "safe_dimension")
    explode = getattr(explosives, "explode", None)
    if not callable(explode):
        return BedExplosionOutcome(False, "explosions_unavailable")
    if str(getattr(explosives, "active_dimension", dimension)) != dimension:
        return BedExplosionOutcome(False, "inactive_dimension")
    target = tuple(map(int, clicked))
    cells = tuple(dict.fromkeys(tuple(map(int, cell)) for cell in bed_cells))
    if len(target) != 3 or not 1 <= len(cells) <= 2 or target not in cells:
        return BedExplosionOutcome(False, "invalid_bed_pair")
    if any(len(cell) != 3 for cell in cells):
        return BedExplosionOutcome(False, "invalid_bed_pair")
    if len(cells) == 2:
        first, second = cells
        if (first[1] != second[1]
                or abs(first[0] - second[0]) + abs(first[2] - second[2]) != 1):
            return BedExplosionOutcome(False, "invalid_bed_pair")
    loaded = getattr(world, "_fluid_cell_loaded", None)
    if callable(loaded) and any(not loaded(cell[0], cell[2]) for cell in cells):
        return BedExplosionOutcome(False, "unloaded_bed")
    rotation = getattr(world, "get_rotation", lambda *_: 0)
    originals = tuple(
        (*cell, int(world.get_block(*cell)), int(rotation(*cell))) for cell in cells
    )
    if any(edit[3] not in _BED_IDS for edit in originals):
        return BedExplosionOutcome(False, "stale_bed")
    if len(cells) == 1:
        # The interaction pair resolver sees unloaded cells as AIR. Never
        # mistake that streaming boundary for an orphaned, safe single half.
        dx, _dy, dz = horizontal_facing_vector(originals[0][4])
        sign = -1 if originals[0][3] in BED_HEAD_BLOCK_IDS else 1
        partner = (target[0] + sign * dx, target[1], target[2] + sign * dz)
        if callable(loaded) and not loaded(partner[0], partner[2]):
            return BedExplosionOutcome(False, "unloaded_bed")
        partner_id = int(world.get_block(*partner))
        if partner_id in _BED_IDS:
            cells += (partner,)
            originals += ((*partner, partner_id, int(rotation(*partner))),)
    removals = tuple((*cell, AIR, 0) for cell in cells)
    try:
        _write_edits(world, removals)
        removed = _matches(world, removals)
    except Exception:
        _write_edits(world, originals)
        if not _matches(world, originals):
            raise RuntimeError("Could not restore a refused bed explosion")
        raise
    if not removed:
        _write_edits(world, originals)
        if not _matches(world, originals):
            raise RuntimeError("Could not restore a refused bed explosion")
        return BedExplosionOutcome(False, "bed_removal_refused")
    # Using the clicked half matches the source position of ordinary bed use.
    # Fire is placed inside the blast before callbacks can respawn the player.
    # Once this call begins, terrain/damage callbacks may already have fired.
    # Do not restore only the bed on a callback exception: that would create
    # reusable explosions. Storage-removal failures above are rolled back.
    blast = explode(
        tuple(value + 0.5 for value in target),
        dimension=dimension,
        source="Bed",
        owner=owner,
        radius=BED_BLAST_RADIUS,
        damage_radius=BED_DAMAGE_RADIUS,
        max_damage=BED_MAX_DAMAGE,
        creates_fire=True,
    )
    return BedExplosionOutcome(True, "exploded", blast)


__all__ = ["BedExplosionOutcome", "detonate_bed"]
