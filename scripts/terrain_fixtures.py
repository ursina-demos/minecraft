"""Original 16-pixel utility-block designs for the public Voxel Clone atlas."""

from PIL import Image, ImageDraw


TEAK = ("#513b39", "#91614c", "#ad7754", "#cf9866")
BRASS = "#e3ae63"
STEEL = "#78949b"
INK = "#263a42"
CHALK = "#ece0b7"
TRANSPARENT = (0, 0, 0, 0)


def canvas(color):
    image = Image.new("RGBA", (16, 16), color)
    return image, ImageDraw.Draw(image)


def timbers(rng, vertical=False):
    image, brush = canvas(TEAK[1])
    for y in (0, 5, 11):
        brush.line((0, y, 15, y), fill=TEAK[0])
        brush.line((0, y + 1, 15, y + 1), fill=TEAK[2])
    for _ in range(12):
        x, y = rng.randrange(16), rng.choice((3, 4, 8, 9, 13, 14))
        brush.line((x, y, min(15, x + rng.randrange(1, 5)), y), fill=TEAK[2])
    return image.transpose(Image.Transpose.ROTATE_90) if vertical else image


def rivet(brush, x, y):
    brush.point((x, y), fill=BRASS)
    brush.point((x, y + 1), fill=INK)


def coffer(name, rng):
    image = timbers(rng)
    d = ImageDraw.Draw(image)
    for x in (2, 12):
        d.rectangle((x, 0, x + 1, 15), fill="#486568")
        for y in (2, 11):
            rivet(d, x, y)
    if name != "chest_top":
        d.line((0, 5, 15, 5), fill=TEAK[0])
        d.line((0, 6, 15, 6), fill=TEAK[3])
    if name == "chest_front":
        d.polygon(((5, 4), (10, 4), (9, 9), (6, 9)), fill=BRASS)
        d.rectangle((7, 6, 8, 7), fill=INK)
    return image


def shelf(rng):
    image = timbers(rng)
    d = ImageDraw.Draw(image)
    colors = ("#668f8a", "#c07557", "#d9b972", "#7789a1", "#9d758b")
    for base in (6, 14):
        d.rectangle((1, base - 5, 14, base), fill=TEAK[0])
        x = 1
        while x < 14:
            w = rng.choice((2, 3))
            top = base - rng.choice((3, 4, 5))
            d.rectangle((x, top, min(14, x + w - 1), base), fill=rng.choice(colors))
            d.point((x, top + 1), fill=CHALK)
            x += w + 1
    return image


def bed(name, rng):
    if "_leg_" in name or name in {"bed_down", "bed_head_north"}:
        image = timbers(rng, vertical="_leg_" in name)
        d = ImageDraw.Draw(image)
        d.line((1, 1, 14, 1), fill=TEAK[3])
        return image

    yarns = {"red": ("#a64d51", "#bf6864", "#d88a76"),
             "white": ("#d5d9c8", "#bcc9be", "#ecedd7"),
             "yellow": ("#d5a649", "#e7bb63", "#a78143")}
    ground, stripe, thread = yarns[name.split("_")[0]]
    image, d = canvas(ground)
    for y in (1, 9):
        for x in range(-4, 16, 8):
            d.line((x, y + 3, x + 4, y, x + 8, y + 3), fill=stripe)
            d.point((x + 4, y + 2), fill=thread)
    if name.endswith("_up"):
        if "_head_" in name:
            d.rounded_rectangle((2, 1, 13, 6), radius=2, fill="#ede5d3")
            d.line((3, 5, 12, 5), fill="#c6bcaa")
        for y in (13, 15):
            d.line((0, y, 15, y), fill=thread)
    else:
        d.rectangle((0, 11, 15, 15), fill=TEAK[1])
        d.line((0, 11, 15, 11), fill=TEAK[3])
    return image


def entryway(name, rng):
    image = timbers(rng, vertical=True)
    d = ImageDraw.Draw(image)
    if name.endswith("top"):
        d.rounded_rectangle((3, 2, 12, 13), radius=3, fill=TEAK[0])
        d.rounded_rectangle((4, 3, 11, 12), radius=2, fill=TRANSPARENT)
        d.line((4, 10, 11, 5), fill=TEAK[3])
        d.line((4, 5, 11, 10), fill=TEAK[2])
    else:
        d.rectangle((3, 3, 12, 13), outline=TEAK[3])
        d.rectangle((11, 2, 13, 3), fill=BRASS)
    return image


def storage_or_desk(name, rng):
    if name.startswith("chest_"):
        return coffer(name, rng)
    if name == "bookshelf":
        return shelf(rng)
    if name.startswith("oak_door_"):
        return entryway(name, rng)
    image = timbers(rng)
    d = ImageDraw.Draw(image)
    if name == "crafting_top":
        d.rectangle((2, 2, 13, 13), fill="#748a7f", outline=TEAK[0])
        d.line((4, 11, 10, 4, 11, 5), fill=CHALK)
        d.line((4, 11, 10, 11), fill=CHALK)
        for x in (4, 8, 12):
            d.point((x, 3), fill=BRASS)
    elif name == "crafting_side":
        d.rectangle((1, 2, 14, 4), fill=TEAK[3])
        for x, bottom in ((3, 10), (7, 13), (11, 9)):
            d.rectangle((x, 5, x + 1, bottom), fill=INK)
            d.rectangle((x, bottom - 2, x + 1, bottom), fill=STEEL)
    elif name == "lectern_top":
        d.polygon(((2, 2), (7, 3), (12, 1), (14, 11), (8, 13), (3, 12)), fill=CHALK)
        d.line((7, 4, 8, 11), fill="#a58663")
        d.line((9, 6, 11, 5), fill="#8b8977")
    elif name.startswith("lectern_"):
        d.line((1, 12, 14, 3), fill=TEAK[3], width=2)
        for x in (2, 13):
            rivet(d, x, 12 if x == 2 else 3)
    return image


def metal_panel(rng):
    image, d = canvas("#546a73")
    for _ in range(15):
        x, y = rng.randrange(16), rng.randrange(16)
        d.line((x, y, x + 1, y), fill="#60777e")
    d.line((0, 15, 15, 15, 15, 0), fill=INK)
    d.line((0, 14, 0, 0, 14, 0), fill=STEEL)
    return image


def workshop(name, rng):
    image = metal_panel(rng)
    d = ImageDraw.Draw(image)
    if name.startswith("furnace"):
        if name.endswith("front"):
            d.rounded_rectangle((2, 4, 13, 13), radius=3, fill=INK)
            d.rounded_rectangle((3, 5, 12, 12), radius=2, fill="#815241")
            for x in range(4, 13, 3):
                d.line((x, 6, x, 11), fill="#322e35")
            d.line((3, 13, 12, 13), fill=BRASS)
        else:
            for n in (3, 7, 11):
                d.line((4, n + 2, 11, n), fill=INK)
    elif name.startswith("grindstone_"):
        if name.endswith("pivot"):
            d.rectangle((4, 4, 11, 11), fill=TEAK[2])
            d.rectangle((6, 6, 9, 9), fill=BRASS)
        else:
            d.ellipse((1, 1, 14, 14), fill="#a3a99b", outline=INK)
            d.arc((2, 2, 13, 13), 205, 288, fill=CHALK)
            d.rectangle((6, 6, 9, 9), fill="#776755")
    elif name == "brewing_stand_base":
        d.polygon(((1, 11), (7, 3), (14, 11)), fill=BRASS, outline=INK)
    else:
        d.rectangle((7, 2, 8, 14), fill=BRASS)
        d.line((2, 5, 12, 5), fill=CHALK)
        for x in (2, 11):
            d.rectangle((x, 6, x + 1, 9), fill=STEEL)
            d.ellipse((x - 1, 8, x + 2, 13), fill="#76b8aa")
    return image


def lattice(name):
    if name in {"rail", "ladder", "item_frame", "spawner"}:
        image, d = canvas(TRANSPARENT)
    else:
        image, d = canvas(INK)
    if name == "rail":
        for y in (1, 6, 12):
            d.rectangle((1, y, 14, y + 2), fill=TEAK[1])
            d.line((1, y, 14, y), fill=TEAK[2])
        for x in (3, 11):
            d.rectangle((x, 0, x + 1, 15), fill=STEEL)
            d.line((x, 0, x, 15), fill="#b0c4bd")
    elif name == "ladder":
        for x in (2, 12):
            d.rectangle((x, 0, x + 1, 15), fill=TEAK[2])
        for y in (3, 10):
            d.line((1, y, 14, y), fill=TEAK[3], width=2)
            for x in (2, 12):
                d.point((x, y), fill=BRASS)
    elif name == "item_frame":
        d.rectangle((0, 0, 15, 15), outline=TEAK[0], width=3)
        d.rectangle((1, 1, 14, 14), outline=BRASS)
        d.rectangle((3, 3, 12, 12), fill="#93685a")
    else:
        if name == "spawner":
            d.rectangle((0, 0, 15, 15), outline=INK, width=2)
        for x in (2, 9):
            d.polygon(((x, 0), (x + 1, 0), (x + 3, 7), (x + 1, 15), (x, 15), (x + 2, 7)), fill=STEEL)
        for y in (3, 11):
            d.line((0, y, 15, y), fill="#607f80", width=2)
            rivet(d, 5, y)
    return image


def light(name, rng):
    image, d = canvas("#98633e")
    if name == "torch":
        d.rectangle((0, 6, 15, 15), fill=TEAK[1])
        d.rectangle((0, 5, 15, 8), fill=BRASS)
        d.line((0, 3, 15, 3), fill="#fff1a7", width=2)
    else:
        d.rectangle((1, 1, 14, 14), fill="#d89a4e", outline=INK)
        d.polygon(((2, 8), (7, 2), (13, 7), (8, 13)), fill="#f3c76e")
        d.polygon(((4, 8), (7, 4), (11, 7), (8, 11)), fill="#fff2b7")
        for x, y in ((2, 2), (13, 13)):
            rivet(d, x, y)
    return image


def tnt(name, rng):
    image, d = canvas("#b66342")
    if name.endswith("side"):
        for x in (0, 5, 10, 15):
            d.line((x, 0, x, 15), fill="#83442f")
        d.polygon(((0, 7), (15, 3), (15, 7), (0, 11)), fill="#364948")
        d.polygon(((5, 6), (9, 5), (11, 8), (6, 9)), fill=BRASS)
    elif name.endswith("top"):
        for x, y in ((3, 3), (11, 4), (6, 11)):
            d.rounded_rectangle((x - 2, y - 2, x + 2, y + 2), radius=1, outline="#763f35")
            d.point((x, y), fill=CHALK)
        d.line((6, 10, 8, 7, 9, 7, 10, 4, 12, 3), fill=INK)
    else:
        d.rectangle((1, 1, 14, 14), outline=TEAK[0])
        d.line((2, 12, 13, 3), fill=TEAK[3], width=2)
    return image


def straw(name, rng):
    image, d = canvas("#b99449")
    for _ in range(30):
        x, y = rng.randrange(16), rng.randrange(16)
        if name.endswith("side"):
            d.line((x, y, x, y + rng.randrange(2, 7)), fill=rng.choice(("#d9b956", "#a17c44", "#e6cd79")))
        else:
            d.line((x, y, x + 1, y + 1), fill=rng.choice(("#8c733f", "#e6cd79")))
    if name.endswith("side"):
        d.line((0, 4, 15, 4), fill="#577c78", width=2)
        d.line((0, 12, 15, 12), fill="#577c78")
    return image


def paint_fixture(name, rng):
    """Return original art for a utility block or None for other materials."""
    if "_bed_" in name or name in {"bed_down", "bed_head_north"}:
        return bed(name, rng)
    if name.startswith(("chest_", "oak_door_", "crafting_", "lectern_")) or name == "bookshelf":
        return storage_or_desk(name, rng)
    if name.startswith(("furnace_", "grindstone_", "brewing_stand")):
        return workshop(name, rng)
    if name in {"rail", "ladder", "iron_bars", "item_frame", "spawner"}:
        return lattice(name)
    if name in {"torch", "lantern", "lamp"}:
        return light(name, rng)
    if name.startswith("tnt_"):
        return tnt(name, rng)
    if name in {"hay_top", "hay_block_top", "hay_side"}:
        return straw(name, rng)
    return None
