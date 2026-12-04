"""Draw the public edition's inventory symbols on a 16-by-16 pixel grid."""

from pathlib import Path
from PIL import Image, ImageDraw

OUT = (
    Path(__file__).resolve().parents[1] / "Exports/VoxelCloneIOS/GameProject/assets/textures/items"
)
INK = "#242b36"
WOOD = "#ba7650"
CORD = "#efc790"
# Main, shaded and lit facets, respectively.
MATERIALS = {
    "wooden": ("#c68453", "#895039", "#f4c18b"),
    "stone": ("#859899", "#546a75", "#cfddce"),
    "iron": ("#aabdc8", "#65748a", "#f0f3db"),
    "golden": ("#f2b74e", "#b86b39", "#ffed91"),
    "diamond": ("#46cdb3", "#34798d", "#b2ffe3"),
    "leather": ("#ab694c", "#734957", "#edb477"),
    "chainmail": ("#829ab4", "#4b5c77", "#c4e6d7"),
}


class Sprite:
    def __init__(self):
        self.image = Image.new("RGBA", (16, 16))
        self.draw = ImageDraw.Draw(self.image)

    def form(self, points, fill):
        self.draw.polygon(points, fill=fill, outline=INK)

    def fill(self, points, color):
        self.draw.polygon(points, fill=color)

    def line(self, points, color, width=1):
        self.draw.line(points, fill=color, width=width)

    def rect(self, xy, color):
        self.draw.rectangle(xy, fill=color)

    def oval(self, xy, color):
        self.draw.ellipse(xy, fill=color, outline=INK)


def gear(s, material, shape):
    main, shade, light = MATERIALS[material]
    if shape == "sword":
        s.form([(5, 10), (10, 2), (14, 1), (14, 5), (7, 12)], main)
        s.line([(7, 9), (12, 3), (13, 3)], light)
        s.line([(2, 14), (6, 10)], INK, 3)
        s.line([(2, 14), (5, 11)], CORD)
        s.line([(3, 8), (9, 13)], INK, 2)
        s.line([(3, 8), (8, 12)], shade)
    elif shape in ("pickaxe", "hoe", "shovel", "axe"):
        s.line([(3, 14), (10, 4)], INK, 4)
        s.line([(3, 13), (10, 3)], WOOD, 2)
        s.line([(4, 13), (6, 10)], CORD)
        if shape == "pickaxe":
            s.form([(1, 4), (5, 2), (10, 2), (14, 6), (15, 11), (12, 8), (9, 5), (5, 4)], main)
            s.line([(4, 3), (9, 3), (12, 5)], light)
        elif shape == "hoe":
            s.form([(4, 1), (12, 3), (14, 5), (13, 7), (9, 5), (5, 5)], main)
            s.line([(5, 2), (11, 4)], light)
        elif shape == "axe":
            s.form(
                [(7, 2), (10, 3), (12, 1), (15, 4), (15, 8), (12, 10), (8, 8), (9, 5), (6, 4)], main
            )
            s.line([(13, 3), (14, 5), (14, 7), (12, 9)], light)
            s.line([(10, 6), (11, 7)], shade)
        else:
            s.form([(7, 7), (8, 3), (12, 1), (15, 2), (15, 6), (11, 9), (9, 9)], main)
            s.line([(9, 6), (10, 4), (13, 3)], light)
    elif shape == "helmet":
        s.form(
            [
                (1, 11),
                (2, 6),
                (5, 3),
                (10, 2),
                (14, 6),
                (14, 12),
                (11, 13),
                (10, 10),
                (5, 10),
                (4, 13),
            ],
            main,
        )
        s.line([(3, 7), (5, 5), (9, 4)], light)
        s.rect((5, 8, 11, 8), shade)
    elif shape == "chestplate":
        s.form(
            [
                (1, 4),
                (5, 2),
                (7, 5),
                (9, 5),
                (11, 2),
                (15, 5),
                (14, 8),
                (12, 8),
                (11, 14),
                (5, 14),
                (4, 9),
                (1, 8),
            ],
            main,
        )
        s.line([(4, 4), (6, 7), (10, 7), (12, 4)], light)
        s.rect((6, 11, 10, 12), shade)
    elif shape == "leggings":
        s.form([(4, 2), (12, 2), (13, 13), (10, 14), (8, 8), (7, 14), (3, 13)], main)
        s.line([(5, 4), (11, 4)], light)
        s.rect((4, 10, 5, 12), shade)
        s.rect((10, 10, 12, 11), shade)
    elif shape == "boots":
        for x, y in [(8, 2), (2, 5)]:
            s.form(
                [
                    (x, y),
                    (x + 4, y),
                    (x + 5, y + 5),
                    (x + 3, y + 8),
                    (x - 2, y + 8),
                    (x - 2, y + 6),
                    (x, y + 5),
                ],
                main,
            )
            s.line([(x + 1, y + 1), (x + 3, y + 1)], light)
            s.line([(x - 1, y + 7), (x + 2, y + 7)], shade)
    else:
        raise ValueError(shape)
    if material == "chainmail":
        for y in range(5, 13, 3):
            for x in range(3 + y % 2, 13, 3):
                if s.image.getpixel((x, y)) == Image.new("RGBA", (1, 1), main).getpixel((0, 0)):
                    s.rect((x, y, x, y), light)


def chunk(s, main, light, shade, kind):
    if kind == "ingot":
        s.form([(1, 8), (6, 4), (14, 4), (15, 8), (10, 12), (2, 12)], main)
        s.fill([(3, 8), (7, 5), (12, 5), (9, 8)], light)
        s.fill([(10, 9), (14, 6), (14, 8), (10, 11)], shade)
    elif kind == "gem":
        s.form([(3, 5), (6, 2), (11, 2), (14, 6), (12, 10), (7, 14), (2, 8)], main)
        s.fill([(4, 6), (7, 3), (9, 3), (6, 7)], light)
        s.fill([(8, 12), (10, 7), (13, 6), (12, 9)], shade)
    elif kind == "shard":
        s.form([(2, 11), (7, 4), (13, 2), (14, 4), (9, 12), (5, 14)], main)
        s.line([(4, 11), (9, 6), (12, 4)], light)
        s.line([(7, 12), (10, 10)], shade)
    else:
        s.form(
            [(1, 10), (3, 6), (6, 5), (7, 3), (12, 4), (14, 8), (13, 12), (9, 14), (4, 13)], main
        )
        s.fill([(3, 8), (6, 6), (8, 7), (6, 9)], light)
        s.fill([(8, 12), (10, 9), (13, 8), (12, 11)], shade)


def produce(s, name):
    if name in ("apple", "potato", "baked_potato", "chorus_fruit", "popped_chorus_fruit"):
        colors = {
            "apple": ("#e15d58", "#ffd79c"),
            "potato": ("#b89457", "#f2d89a"),
            "baked_potato": ("#df9854", "#fff0ad"),
            "chorus_fruit": ("#9875c1", "#ead4fb"),
            "popped_chorus_fruit": ("#d7b4cb", "#fff2bc"),
        }
        base, shine = colors[name]
        s.oval((2, 4, 13, 14), base)
        s.line([(4, 8), (5, 6), (7, 6)], shine)
        if name == "apple":
            s.line([(8, 5), (9, 1)], INK)
            s.fill([(9, 3), (12, 1), (14, 2), (11, 4)], "#6aa65f")
        elif name == "baked_potato":
            s.line([(5, 11), (7, 9), (9, 9), (11, 7)], shine, 2)
        elif "chorus" in name:
            for x, y in [(3, 6), (11, 5), (9, 12)]:
                s.rect((x, y, x + 1, y + 1), shine)
        else:
            s.line([(10, 11), (11, 10)], "#866d4e")
    elif (
        name in ("chicken", "mutton", "beef", "porkchop")
        or name.startswith("cooked_")
        or name == "rotten_flesh"
    ):
        food = name.removeprefix("cooked_")
        base, pale = {
            "chicken": ("#ebb6a5", "#f8dbbd"),
            "beef": ("#c46a71", "#ffe1b9"),
            "porkchop": ("#df8e98", "#ffe5cf"),
            "mutton": ("#bc7c76", "#f2d4b8"),
            "rotten_flesh": ("#8d7560", "#b9ac68"),
        }[food]
        if name.startswith("cooked_"):
            base, pale = "#a66140", "#efb06e"
        if food in ("chicken", "mutton"):
            s.line([(5, 11), (2, 14)], INK, 3)
            s.line([(5, 11), (2, 14)], "#e4d7b4")
            if food == "mutton":
                s.form([(3, 8), (7, 4), (13, 4), (14, 8), (11, 11), (6, 12)], base)
            else:
                s.oval((4, 2, 14, 12), base)
            s.line([(7, 6), (9, 5), (11, 5)], pale)
        else:
            s.form(
                [(1, 8), (5, 4), (8, 4), (12, 2), (15, 5), (14, 10), (11, 13), (5, 13), (2, 11)],
                base,
            )
            s.line([(3, 9), (5, 11), (9, 11), (12, 9)], pale)
            if food == "porkchop":
                s.oval((10, 4, 13, 7), pale)
        if name.startswith("cooked_"):
            s.line([(8, 7), (10, 6)], "#674535")
            s.line([(10, 9), (12, 8)], "#674535")
    elif name == "bread":
        s.form([(1, 10), (3, 6), (9, 3), (13, 3), (15, 6), (14, 9), (8, 13), (3, 13)], "#cc864c")
        for x, y in [(5, 7), (8, 5), (11, 4)]:
            s.line([(x, y), (x + 2, y + 2)], "#f5cd83")
    elif name == "carrot":
        s.form([(2, 14), (5, 6), (8, 4), (11, 5), (12, 8), (8, 11)], "#ef9544")
        s.line([(2, 13), (7, 7)], "#ffcd78")
        for end in [(9, 1), (13, 1), (15, 4)]:
            s.line([(10, 6), end], "#63976b", 2)
    elif name == "wheat":
        s.line([(5, 15), (9, 1)], "#9a733d", 2)
        for x, y in [(6, 10), (7, 7), (8, 4)]:
            s.fill([(x, y + 2), (x - 3, y), (x - 3, y - 3), (x, y - 1)], "#dfb759")
            s.fill([(x + 1, y + 1), (x + 3, y - 2), (x + 5, y - 3), (x + 4, y)], "#f6d87c")
    elif name == "egg" or name.endswith("_spawn_egg"):
        base, spot = {
            "egg": ("#f5dec2", "#cda989"),
            "blaze_spawn_egg": ("#eaa64e", "#854758"),
            "silverfish_spawn_egg": ("#9fb4a6", "#536c82"),
        }[name]
        s.oval((3, 3, 12, 14), base)
        s.line([(5, 8), (6, 6)], "#fff0d3")
        for x, y in [(9, 7), (6, 11), (10, 10)]:
            s.rect((x, y, x + 1, y + 1), spot)
    else:
        return False
    return True


def miscellaneous(s, name):
    if produce(s, name):
        return
    stones = {
        "coal": ("#505367", "#aab0a6", "#393e53", "rock"),
        "charcoal": ("#695452", "#c09a7a", "#4c4249", "shard"),
        "flint": ("#7388a8", "#d2ddde", "#4f5a78", "shard"),
        "raw_gold": ("#d89d43", "#fce57e", "#9e5d36", "rock"),
        "raw_iron": ("#b19a89", "#e6d7bc", "#7e716f", "rock"),
        "gold_nugget": ("#ebbc66", "#fff09e", "#a37439", "rock"),
        "iron_nugget": ("#98adba", "#e3e6db", "#657587", "rock"),
        "gold_ingot": ("#e8ac55", "#ffdf81", "#a86c3b", "ingot"),
        "iron_ingot": ("#acbcc4", "#ebefdf", "#728193", "ingot"),
        "brick": ("#bc755c", "#e9a47f", "#8f554b", "ingot"),
        "nether_brick": ("#80576a", "#b17d83", "#573b52", "ingot"),
        "diamond": ("#48bdb9", "#b6fae8", "#367a96", "gem"),
        "emerald": ("#67ad77", "#d7ec96", "#3c785d", "shard"),
        "end_crystal": ("#b37ce2", "#fcddfc", "#705398", "gem"),
    }
    if name in stones:
        chunk(s, *stones[name])
        if name.endswith("_nugget"):
            small = s.image.resize((11, 11), Image.Resampling.NEAREST)
            s.image.paste((0, 0, 0, 0), (0, 0, 16, 16))
            s.image.paste(small, (3, 3))
    elif name in ("bucket", "water_bucket", "milk_bucket", "lava_bucket"):
        s.draw.arc((3, 0, 12, 10), 180, 360, fill=INK, width=2)
        s.form([(1, 6), (14, 6), (12, 14), (4, 14)], "#8797a2")
        s.line([(3, 9), (4, 12)], "#dce5d8")
        s.rect(
            (3, 7, 12, 8),
            {
                "bucket": "#485569",
                "water_bucket": "#438cc3",
                "milk_bucket": "#ffefd2",
                "lava_bucket": "#f28344",
            }[name],
        )
    elif name in ("ender_pearl", "ender_eye", "magma_cream", "spider_eye"):
        base = {
            "ender_pearl": "#446e85",
            "ender_eye": "#58ae8a",
            "magma_cream": "#ec8f4e",
            "spider_eye": "#a45a78",
        }[name]
        s.oval((2, 2, 13, 13), base)
        s.line([(4, 7), (5, 5), (7, 4)], "#d6eed2")
        if name in ("ender_eye", "spider_eye"):
            s.oval((7, 5, 10, 10), INK)
        elif name == "magma_cream":
            s.line([(4, 10), (7, 8), (9, 9), (12, 6)], "#ffe680", 2)
    elif name in ("blaze_rod", "stick", "bone", "arrow"):
        color = {"stick": WOOD, "bone": "#e9dcb5", "arrow": "#cbac83", "blaze_rod": "#ffb04e"}[name]
        s.line([(3, 13), (12, 3)], INK, 4 if name != "arrow" else 3)
        s.line([(3, 13), (12, 3)], color, 2 if name != "arrow" else 1)
        if name == "bone":
            for x, y in [(2, 11), (4, 13), (10, 2), (12, 4)]:
                s.oval((x - 1, y - 1, x + 1, y + 1), color)
        elif name == "arrow":
            s.form([(9, 4), (14, 1), (13, 6)], "#d4e5e0")
            s.fill([(1, 12), (2, 9), (4, 10), (6, 12), (3, 14)], "#ccccae")
        elif name == "blaze_rod":
            for x, y in [(4, 10), (7, 7), (10, 4)]:
                s.rect((x, y, x + 1, y + 1), "#fff08c")
    elif name in ("bow", "bow_pulling_0", "bow_pulling_1", "bow_pulling_2", "crossbow"):
        varied = {
            "bow": 3,
            "bow_pulling_0": 5,
            "bow_pulling_1": 7,
            "bow_pulling_2": 9,
            "crossbow": 8,
        }[name]
        if name == "crossbow":
            s.line([(3, 13), (12, 3)], INK, 4)
            s.line([(3, 13), (12, 3)], WOOD, 2)
            s.line([(3, 2), (3, 5), (10, 9), (13, 11), (15, 11)], "#a86a46", 2)
            s.line([(3, 2), (7, 9), (15, 11)], CORD)
        else:
            s.line([(3, 2), (8, 2), (12, 5), (13, 9), (10, 14)], INK, 3)
            s.line([(3, 2), (8, 2), (11, 5), (12, 9), (10, 14)], WOOD, 2)
            s.line([(3, 2), (11 - varied, 10), (10, 14)], CORD)
    elif name in ("blaze_powder", "gunpowder", "green_dye"):
        fill, shine = {
            "blaze_powder": ("#f39c4c", "#ffe094"),
            "gunpowder": ("#777d85", "#c7c1af"),
            "green_dye": ("#638e57", "#c2cf79"),
        }[name]
        for x, y, sz in [(5, 3, 2), (11, 5, 1), (3, 9, 2), (8, 10, 2), (13, 12, 1), (4, 14, 1)]:
            s.form([(x - sz, y + 1), (x, y - sz), (x + sz, y), (x + sz, y + 1)], fill)
            s.rect((x, y - 1, x, y), shine)
    elif name in ("paper", "book", "item_frame", "oak_door"):
        if name == "item_frame":
            s.form([(1, 3), (11, 1), (14, 3), (14, 12), (4, 15), (1, 12)], WOOD)
            s.fill([(4, 5), (11, 3), (11, 10), (4, 12)], "#635a54")
            s.line([(4, 4), (10, 3)], CORD)
        elif name == "oak_door":
            s.form([(4, 1), (12, 1), (12, 15), (4, 15)], WOOD)
            s.rect((6, 3, 10, 7), "#677f86")
            s.rect((10, 10, 11, 10), CORD)
        else:
            s.form(
                [(1, 5), (9, 1), (14, 4), (14, 11), (7, 15), (1, 12)],
                "#53727d" if name == "book" else "#e4d8ac",
            )
            s.fill([(3, 5), (9, 2), (12, 4), (7, 7)], "#fff1cb")
            s.line([(8, 8), (13, 5)], "#af9c7d")
            if name == "book":
                s.line([(6, 8), (6, 13)], "#dc9a66")
    elif name in ("flint_and_steel", "shears"):
        if name == "flint_and_steel":
            s.draw.arc((2, 1, 13, 13), 40, 295, fill="#aabec3", width=3)
            s.form([(5, 13), (9, 7), (13, 9), (10, 14)], "#595c76")
        else:
            s.line([(4, 4), (11, 13)], "#a7c3c4", 2)
            s.line([(12, 3), (4, 12)], "#d8dac7", 2)
            s.oval((1, 10, 6, 15), "#cb8255")
            s.rect((3, 12, 4, 13), INK)
            s.oval((9, 10, 14, 15), "#cb8255")
            s.rect((11, 12, 12, 13), INK)
    elif name == "boat":
        s.form([(0, 8), (5, 7), (10, 3), (15, 3), (13, 10), (5, 14), (2, 13)], WOOD)
        s.fill([(3, 9), (10, 5), (13, 4), (11, 8), (5, 11)], "#765447")
        s.line([(2, 6), (10, 9)], CORD, 2)
    elif name in ("leather", "feather", "elytra"):
        if name == "leather":
            s.form(
                [
                    (2, 2),
                    (6, 3),
                    (9, 4),
                    (13, 2),
                    (14, 5),
                    (11, 9),
                    (13, 13),
                    (10, 14),
                    (7, 12),
                    (3, 14),
                    (1, 11),
                    (4, 7),
                ],
                "#b77856",
            )
            s.line([(6, 5), (8, 6), (11, 5)], "#e0ad7b")
        elif name == "elytra":
            s.form([(6, 2), (7, 4), (5, 11), (1, 14), (1, 9)], "#8d92c3")
            s.form([(9, 2), (10, 3), (14, 10), (14, 14), (10, 12), (8, 5)], "#ae9cce")
            s.line([(3, 11), (5, 6)], "#ded2eb")
            s.line([(11, 9), (13, 12)], "#e6d9db")
        else:
            s.form([(3, 13), (4, 8), (8, 3), (13, 1), (12, 7), (8, 11)], "#cfddd4")
            s.line([(2, 15), (10, 5)], "#938b7d")
    elif name == "string":
        for box in [(2, 4, 9, 11), (6, 3, 13, 10), (3, 6, 10, 13)]:
            s.draw.arc(box, 15, 320, fill="#e8dcc5", width=2)
        s.line([(10, 10), (13, 12), (15, 11)], "#d0ba9a")
    elif name == "nether_star":
        s.form(
            [(8, 0), (10, 5), (15, 7), (10, 9), (9, 15), (6, 11), (2, 12), (4, 7), (1, 4), (6, 5)],
            "#e8ce89",
        )
        s.fill([(8, 4), (10, 7), (8, 10), (6, 7)], "#fff4cc")
    elif name in ("wither_skeleton_skull", "shulker_shell"):
        if name == "wither_skeleton_skull":
            s.form(
                [
                    (2, 4),
                    (5, 2),
                    (11, 2),
                    (14, 5),
                    (13, 11),
                    (10, 12),
                    (10, 14),
                    (5, 14),
                    (5, 12),
                    (2, 11),
                ],
                "#6b7182",
            )
            s.rect((4, 6, 6, 8), INK)
            s.rect((10, 6, 12, 8), INK)
            s.rect((7, 10, 9, 11), INK)
        else:
            s.form([(1, 10), (4, 5), (8, 2), (13, 3), (15, 8), (11, 12), (4, 14)], "#a783bc")
            s.line([(3, 11), (9, 9), (12, 5)], "#dbb2ca", 2)
            s.line([(6, 12), (12, 10)], "#785890")
    elif name == "poppy":
        s.line([(6, 15), (8, 5)], "#659672", 2)
        s.fill([(7, 12), (11, 8), (13, 8), (10, 12)], "#8bb778")
        s.form([(3, 3), (6, 2), (8, 3), (11, 1), (13, 4), (11, 7), (8, 9), (4, 7)], "#ef7466")
        s.rect((7, 5, 9, 6), "#ffd98b")
    elif name == "tnt":
        s.form([(1, 5), (9, 2), (14, 4), (14, 12), (5, 15), (1, 12)], "#d77d55")
        s.line([(2, 6), (5, 8), (13, 5)], "#ebcd85", 2)
        s.line([(5, 9), (5, 13)], "#985436")
        s.line([(9, 3), (8, 1), (10, 0)], INK)
    else:
        raise ValueError(f"No icon design for {name}")


MISC_ITEMS = """
apple arrow baked_potato beef blaze_powder blaze_rod blaze_spawn_egg boat bone
book bow bow_pulling_0 bow_pulling_1 bow_pulling_2 bread brick bucket carrot
charcoal chicken chorus_fruit coal cooked_beef cooked_chicken cooked_mutton
cooked_porkchop crossbow diamond egg elytra emerald end_crystal ender_eye
ender_pearl feather flint flint_and_steel gold_ingot gold_nugget green_dye
gunpowder iron_ingot iron_nugget item_frame lava_bucket leather magma_cream
milk_bucket mutton nether_brick nether_star oak_door paper popped_chorus_fruit
poppy porkchop potato raw_gold raw_iron rotten_flesh shears shulker_shell
silverfish_spawn_egg spider_eye stick string tnt water_bucket wheat wither_skeleton_skull
""".split()


def save(sprite, name):
    if sprite.image.getbbox() is None:
        raise ValueError(f"Empty sprite: {name}")
    sprite.image.save(OUT / (name + ".png"))


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for name in MISC_ITEMS:
        sprite = Sprite()
        miscellaneous(sprite, name)
        save(sprite, name)
    for material in MATERIALS:
        shapes = []
        if material in ("wooden", "stone", "iron", "diamond"):
            shapes.extend(("axe", "hoe", "pickaxe", "shovel", "sword"))
        elif material == "golden":
            shapes.extend(("axe", "sword"))
        if material in ("iron", "golden", "diamond", "leather", "chainmail"):
            shapes.extend(("boots", "chestplate", "helmet", "leggings"))
        for shape in shapes:
            sprite = Sprite()
            gear(sprite, material, shape)
            save(sprite, material + "_" + shape)


if __name__ == "__main__":
    main()
