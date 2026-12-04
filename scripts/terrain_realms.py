"""Original 16-pixel materials for the volcanic and high-island realms."""

from math import cos, floor, pi, sin

from PIL import Image, ImageDraw


SIZE = 16
TAU = 2 * pi

# Each stone runs from the color of a cut edge to a sunlit facet.
BASALT = ("#263747", "#39495a", "#465970", "#5a6e7c", "#728695")
OBSIDIAN = ("#181a2f", "#222843", "#303859", "#4a4b70", "#756d92")
CINDER = ("#50283d", "#704052", "#8e4b54", "#a95c59", "#c47e68")
BONE = ("#b4a47d", "#c8bf91", "#d9d4a9", "#e0e1b5", "#f2ecc9")
PURPLE = ("#5c526e", "#866f95", "#a38bae", "#b99cb7", "#d7bec9")
CREAM = ("#b4aba2", "#cfc1b2", "#e0d4c6", "#e8e2d4", "#fcf4e4")
TEAL = ("#173f4a", "#265c60", "#337a72", "#5a9c87", "#92c49e")
RUBY = ("#4e283d", "#73334d", "#a04858", "#bf6164", "#e38c70")
PORTAL = ("#205651", "#32776d", "#4b8f77", "#79b188", "#d7d09c")


def _surface(colors, rng, stretch_x=1, stretch_y=1):
    """Tileable, terraced facets with independent broad and fine detail."""
    grain = [[rng.uniform(-1, 1) for _ in range(4)] for _ in range(4)]
    image = Image.new("RGBA", (SIZE, SIZE))
    drawing = ImageDraw.Draw(image)
    for y in range(SIZE):
        for x in range(SIZE):
            u, v = x * stretch_x / 4, y * stretch_y / 4
            i, j = floor(u), floor(v)
            a, b = u - i, v - j
            def lattice(dx, dy):
                return grain[(j + dy) % 4][(i + dx) % 4]
            band = ((1 - b) * ((1 - a) * lattice(0, 0) + a * lattice(1, 0))
                    + b * ((1 - a) * lattice(0, 1) + a * lattice(1, 1)))
            tone = min(4, max(0, round(2 + band * 1.65 + rng.uniform(-0.45, 0.45))))
            drawing.point((x, y), fill=colors[tone])
    return image


def _veins(image, rng, dark, light, density=7):
    drawing = ImageDraw.Draw(image)
    for _ in range(density):
        x, y = rng.randrange(16), rng.randrange(16)
        drawing.line((x, y, x + 2, y - 1), fill=dark)
        drawing.point(((x + 1) % 16, (y + 1) % 16), fill=light)
    return image


def _bricks(colors, rng):
    im = _surface(colors, rng)
    d = ImageDraw.Draw(im)
    for row in range(4):
        y = 4 * row
        d.line((0, y, 15, y), fill=colors[0])
        for x in range(-8 + 4 * (row % 2), 16, 8):
            d.line((x, y, x, y + 3), fill=colors[0])
            d.line((x + 1, y + 1, x + 5, y + 1), fill=colors[3])
    return im


def _molten(rng, cooled):
    colors = ("#602935", "#a03e35", "#e26538", "#fc9d49", "#ffda79")
    img = _surface(colors, rng)
    d = ImageDraw.Draw(img)
    for y in range(16):
        for x in range(16):
            flow = sin(TAU * x / 16 + .85 * cos(TAU * y / 16))
            flow += .72 * sin(TAU * (x + y) / 16) + .18 * cos(TAU * y * 3 / 16)
            if cooled and abs(flow) > .27:
                shade = ("#443443", "#4d3b49", "#59424c")
                d.point((x, y), fill=rng.choice(shade))
            else:
                tone = 4 - min(3, floor(abs(flow) * 2.5))
                d.point((x, y), fill=colors[tone])
    return img


def _ring(im, bbox, edge, inset):
    x, y, right, bottom = bbox
    d = ImageDraw.Draw(im)
    corners = [(x+2,y), (right-2,y), (right,y+2), (right,bottom-2),
               (right-2,bottom), (x+2,bottom), (x,bottom-2), (x,y+2)]
    d.polygon(corners, fill=inset, outline=edge)


def _fungus(name, rng, colors):
    im = _surface(colors, rng, stretch_x=2)
    d = ImageDraw.Draw(im)
    if "planks" in name:
        for i in range(4):
            y = i * 4
            d.line((0, y, 15, y), fill=colors[0])
            join = (i * 7 + 4) % 16
            d.line((join, y + 1, join, y + 3), fill=colors[1])
            d.line((join + 2, y + 1, join + 5, y + 1), fill=colors[4])
    elif "stem_top" in name:
        _ring(im, (2,1,13,14), colors[1], colors[3])
        _ring(im, (5,4,10,11), colors[0], colors[2])
    elif "stem_side" in name:
        for x in (2,8,13):
            d.line([(x,0),(x,4),(x-2,6),(x-2,10),(x,12),(x,15)], fill=colors[1])
            d.point((x-1,7), fill=colors[4])
    elif "nylium_side" in name:
        rock = _surface(CINDER, rng)
        for x in range(SIZE):
            depth = 4 + round(2*cos(TAU*x/16)) + rng.randrange(2)
            rock.paste(im.crop((x,0,x+1,depth)), (x,0))
        im = rock
    else:
        for _ in range(17):
            x, y = rng.randrange(16), rng.randrange(16)
            d.line((x,y,x+2,y-1), fill=colors[4])
            d.point((x+1,y+1), fill=colors[1])
    return im


def _portal_tile(name, rng):
    if name == "nether_portal":
        tints = ("#372649", "#543a77", "#765598", "#a778bd", "#dfb3d2")
        im = _surface(tints, rng)
        d = ImageDraw.Draw(im)
        for y in range(16):
            for x in range(16):
                wave = cos(TAU*(x/16 + .20*cos(TAU*y/16)))
                level = min(4, floor(2.4 + 2.15 * wave))
                d.point((x,y), fill=tints[level])
        return im
    im = _surface(PORTAL, rng)
    d = ImageDraw.Draw(im)
    if name.endswith("_side"):
        for y in (2, 13):
            d.line((0,y,15,y), fill=PORTAL[0])
        for x in range(1,16,5):
            d.line([(x,7),(x+2,9),(x+4,7)], fill=PORTAL[4])
    elif name.endswith("_eye"):
        _ring(im,(1,1,14,14),PORTAL[0],PORTAL[3])
        d.polygon([(7,3),(12,7),(8,12),(3,8)], fill="#263951")
        d.polygon([(8,5),(10,7),(7,10),(6,8)], fill="#f3be75")
        d.point((8,6),fill="#fff2c7")
    else:
        _ring(im,(1,1,14,14),PORTAL[0],PORTAL[3])
        _ring(im,(4,4,11,11),PORTAL[4],PORTAL[1])
    return im


def _carved(name, rng):
    if name == "end_rod":
        return _veins(_surface(CREAM, rng, stretch_x=2), rng, "#c8b1aa", "#fff1bd", 4)
    if name == "dragon_egg":
        return _veins(_surface(OBSIDIAN, rng), rng, "#201f38", "#a77b98", 8)
    if name.startswith("wither_skeleton_skull"):
        im = _surface(BASALT, rng)
        if name.endswith("front"):
            d = ImageDraw.Draw(im)
            d.rectangle((2,6,6,7),fill=BASALT[0])
            d.rectangle((9,6,13,7),fill=BASALT[0])
            d.line((5,11,11,11), fill=BASALT[1])
        return im
    if name.startswith("chorus"):
        im = _surface(PURPLE, rng, stretch_x=2)
        d = ImageDraw.Draw(im)
        for x in (2,6,12):
            d.line([(x,0),(x+1,5),(x,8),(x-1,12),(x,15)],fill=PURPLE[1])
        if name.endswith("flower"):
            for x,y in [(2,5),(9,2),(6,11)]:
                d.polygon([(x,y),(x+2,y-2),(x+4,y),(x+2,y+2)],fill="#efa7ac")
                d.point((x+2,y),fill="#ffe9ac")
        return im
    if name.startswith("shulker_box"):
        im = _surface(PURPLE, rng)
        d = ImageDraw.Draw(im)
        if name.endswith(("top","bottom")):
            _ring(im,(2,2,13,13),PURPLE[1],PURPLE[2])
            d.polygon([(8,4),(11,8),(8,11),(4,8)],fill=PURPLE[3])
        else:
            d.line([(0,8),(4,8),(6,10),(9,10),(11,8),(15,8)],fill=PURPLE[0],width=2)
            d.rectangle((6,7,9,8),fill="#e1c47f")
        return im
    return None


def paint_realm(name, rng):
    """Paint the named tile in place in the game's material vocabulary."""
    if name in {"lava", "magma"}:
        return _molten(rng, name == "magma")
    if name in {"nether_portal","end_portal_frame_side","end_portal_frame_top","end_portal_frame_eye"}:
        return _portal_tile(name, rng)
    if name.startswith(("warped_", "crimson_")) or name == "nether_wart_block":
        return _fungus(name, rng, TEAL if name.startswith("warped_") else RUBY)
    if name in {"glowstone","shroomlight"}:
        base = ("#904949", "#b95e43", "#d6834e", "#f4bf72", "#fff2ac")
        im = _surface(base, rng)
        d = ImageDraw.Draw(im)
        for x, y in ((2,4),(8,1),(12,6),(6,10),(1,14),(12,13)):
            d.polygon([(x-2,y),(x,y-2),(x+2,y),(x,y+2)], fill=base[3])
            d.point((x,y),fill=base[4])
        return im
    if name.endswith("bricks") and name in {"polished_blackstone_bricks","nether_bricks","end_stone_bricks"}:
        return _bricks({"polished_blackstone_bricks": OBSIDIAN, "nether_bricks": CINDER, "end_stone_bricks": BONE}[name], rng)
    if name.startswith(("basalt_", "blackstone_")) or name in {"obsidian","gilded_blackstone","nether_gold_ore","netherrack","end_stone","soul_sand","soul_soil"}:
        colors = BASALT if name.startswith("basalt_") else OBSIDIAN
        if name in {"netherrack","nether_gold_ore"}:
            colors = CINDER
        if name == "end_stone":
            colors = BONE
        if name.startswith("soul_"):
            colors = ("#45373e","#5c4850","#72585a","#896761","#9f8173")
        im = _surface(colors, rng, stretch_x=2 if name.endswith("_side") else 1)
        if name in {"gilded_blackstone","nether_gold_ore"}:
            return _veins(im, rng, "#c68045", "#ffe394", 11)
        return _veins(im, rng, colors[1], colors[3])
    if name.startswith(("purpur_","quartz_")) or name.startswith("end_city_decor_"):
        colors = CREAM if name.startswith("quartz_") else PURPLE
        if name == "end_city_decor_02":
            colors = TEAL
        elif name in {"end_city_decor_01", "end_city_decor_03"}:
            colors = ("#9b682f", "#b48747", "#c99a50", "#dfb76d", "#f7de8a")
        im = _surface(colors, rng)
        d = ImageDraw.Draw(im)
        if name == "purpur_block":
            d.line([(0,7),(7,0),(15,8),(8,15),(0,7)],fill=colors[3])
        elif name.endswith("_side"):
            for x in (1,5,11):
                d.line((x,0,x,15), fill=colors[1])
                d.line((x+1,0,x+1,15), fill=colors[3])
        elif name.startswith("end_city_decor_"):
            idx = int(name.rsplit("_",1)[1])
            if idx == 1:
                _ring(im,(2,2,13,13),colors[0],colors[3])
                d.polygon([(8,3),(12,8),(8,12),(4,8)],fill=colors[4])
            else:
                d.line([(0,2+idx%4),(6,8+idx%4),(12,2+idx%4),(15,5+idx%4)],fill=colors[0],width=2)
                d.line([(0,8+idx%3),(6,14+idx%3),(12,8+idx%3),(15,11+idx%3)],fill=colors[3])
        else:
            _ring(im,(2,2,13,13),colors[1],colors[3])
        return im
    return _carved(name, rng)
