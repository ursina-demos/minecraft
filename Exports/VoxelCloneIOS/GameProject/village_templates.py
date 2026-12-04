"""Village buildings designed for Voxel Clone.

A building is a stack of horizontal floor plans. Rows run from north to
south and each character is a block role resolved by the biome palette.
The west entrance faces the settlement road after terrain placement.
"""

from __future__ import annotations


def building(width: int, depth: int, floors: int, furniture: str, variant: int):
    ceiling = floors * 4
    material = [[[" " for x in range(width)] for z in range(depth)]
                for y in range(ceiling + 3)]
    facing = [[["." for x in range(width)] for z in range(depth)]
              for y in range(ceiling + 3)]

    def put(x: int, y: int, z: int, role: str, direction: str = "."):
        material[y][z][x] = role
        facing[y][z][x] = direction

    for z in range(depth):
        for x in range(width):
            edge_x = x in (0, width - 1)
            edge_z = z in (0, depth - 1)
            for y in range(ceiling + 1):
                if y == 0:
                    role = "c" if edge_x or edge_z else "P"
                elif edge_x and edge_z:
                    role = "B"
                elif y % 4 == 0:
                    role = "P"
                elif edge_x or edge_z:
                    offset = z if edge_x else x
                    glass = y % 4 in (2, 3) and offset % 4 in (1, 2)
                    role = "G" if glass else ("W" if variant % 2 else "c")
                else:
                    continue
                put(x, y, z, role)
            # A stepped shed roof with a strip of clerestory windows.
            step = 1 if x >= width // 2 else 0
            put(x, ceiling + 1 + step, z, "P")
            if x == width // 2:
                put(x, ceiling + 1, z, "G")

    door_z = depth // 2
    for y in (1, 2):
        put(0, y, door_z, "D", "3")
    put(1, 1, 1, "L")
    for pos, role in enumerate(furniture):
        put(width - 2, 1, 1 + pos, role)
    if furniture.startswith("E") or furniture.startswith("e"):
        bed = furniture[0]
        put(width - 2, 1, 1, bed, "3")
        put(width - 3, 1, 1, bed, "3")
    for floor in range(1, floors):
        # A ladder and trap opening connect the tower galleries.
        for y in range(1, 4 * floor + 1):
            put(1, y, depth - 2, "l", "1")
        put(width - 2, floor * 4 + 1, depth - 2, "L")

    def layers(grid):
        return tuple(tuple("".join(row) for row in level) for level in grid)

    return layers(material), layers(facing)


_plans = {
    "house": (7, 7, 1, "EJ", 0), "house_2": (7, 7, 1, "eK", 1),
    "house_3": (7, 7, 1, "eJ", 2), "house_4": (7, 7, 1, "EK", 3),
    "smithy": (9, 7, 1, "UjJ", 0), "library": (7, 9, 1, "KKkKK", 1),
    "tower": (5, 7, 2, "q", 0),
}
VILLAGE_TEMPLATES = {}
VILLAGE_TEMPLATE_ROTATIONS = {}
for _kind, _spec in _plans.items():
    VILLAGE_TEMPLATES[_kind], VILLAGE_TEMPLATE_ROTATIONS[_kind] = building(*_spec)
