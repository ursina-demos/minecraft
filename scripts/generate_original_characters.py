"""Generate the game's creature swatch atlases from its own model palettes."""
from pathlib import Path
import json
import sys

from PIL import Image

GAME = Path(__file__).resolve().parents[1] / "Exports" / "VoxelCloneIOS" / "GameProject"
sys.path.insert(0, str(GAME))
from mob_blueprints import BLUEPRINT_BY_KEY


def material_shade(species, part, index, x, y):
    """Eight-pixel material studies, repeated on the six sides of each solid."""
    if species == "enderman":
        if part.startswith("eye_"):
            return 3 if x in (4, 5) else -2
        # A few broken vertical facets are visible against the deep plum stone.
        return (6 if (x + index) % 7 == (y // 3) else 0) - (3 if y == 7 else 0)
    if species == "creeper":
        # Clusters of lichen grow around the same nodules on each face.
        speck = (x + index * 3) % 8, (y + index * 5) % 8
        if speck in ((1, 2), (2, 2), (2, 3), (6, 6), (7, 5)):
            return 17
        return -10 if speck in ((0, 6), (1, 5), (5, 1)) else 0
    if species == "skeleton":
        # Small dark pores and pale horizontal striations mark the chalk bones.
        if (x + index * 2) % 8 == 3 and y in (2, 3):
            return -14
        return 6 if (y + index) % 8 == 1 and x in (1, 2, 3, 5) else 0
    # Alternating woven stripes bounded by an inset selvedge.
    shade = 3 if (x + 2 * y + index) % 7 in (1, 2) else 0
    shade += (2 - (y // 2)) * 2
    if x in (0, 7) or y == 7:
        shade -= 5
    return shade


def draw_skin(key, blueprint):
    """Fill an 8 × 8 swatch per model part, in model-sheet order."""
    image = Image.new("RGB", (64, 64), (38, 51, 65))
    for index, part in enumerate(blueprint.parts):
        base = tuple(round(c * 255) for c in part.color[:3])
        if key == "wolf_angry" and part.name.startswith("eye_"):
            base = (245, 124, 84)
        x0, y0 = (index % 8) * 8, (index // 8) * 8
        for y in range(8):
            for x in range(8):
                shade = material_shade(key, part.name, index, x, y)
                image.putpixel((x0 + x, y0 + y), tuple(max(0, min(255, v + shade)) for v in base))
    return image


def main():
    directory = GAME / "assets/textures/mobs"
    directory.mkdir(parents=True, exist_ok=True)
    entries = {}
    for key in sorted(set(BLUEPRINT_BY_KEY) | {"wolf_angry"}):
        blueprint = BLUEPRINT_BY_KEY["wolf" if key == "wolf_angry" else key]
        name = f"{key}.png"
        draw_skin(key, blueprint).save(directory / name)
        entries[key] = {"file": name}
    (directory / "manifest.json").write_text(json.dumps(
        {"render_mode": "original-atlas", "mobs": entries}, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
