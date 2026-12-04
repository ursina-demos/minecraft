"""Low wooden cot, drawn as two adjacent mattress panels on inset runners.

Geometry is measured on the project's 16-unit block grid. The face slots keep
existing block identifiers and atlas indices stable across saved worlds.
"""

from __future__ import annotations


BED_MATTRESS_BOX = (1, 4, 0, 15, 8, 16)

# One pair of short wooden runners supports each half of the cot. Both
# halves meet flush at the middle and leave space around the two outer ends.
BED_LEG_BOXES = {
    "foot": ((2, 0, 6, 4, 4, 14), (12, 0, 6, 14, 4, 14)),
    "head": ((2, 0, 2, 4, 4, 10), (12, 0, 2, 14, 4, 10)),
}
_RUNNER_FACES = ("down", "north", "south", "west", "east")


def _runner_tiles():
    index = 140
    for colour in ("red", "white", "yellow"):
        for part, runners in BED_LEG_BOXES.items():
            for leg, box in enumerate(runners):
                for face in _RUNNER_FACES:
                    yield {
                        "tile_index": index,
                        "name": f"{colour}_bed_{part}_leg_{leg}_{face}",
                        "colour": colour,
                        "part": part,
                        "leg": leg,
                        "face": face,
                        "box": box,
                    }
                    index += 1


BED_LEG_TILE_SPECS = tuple(_runner_tiles())
BED_LEG_TILE_NAMES = tuple(spec["name"] for spec in BED_LEG_TILE_SPECS)
