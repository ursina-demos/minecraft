"""Draw the public edition's explorer, wearables, guild uniforms and darts."""
from pathlib import Path
import sys

from PIL import Image, ImageColor, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
GAME = ROOT / "Exports" / "VoxelCloneIOS" / "GameProject"
TEXTURES = GAME / "assets" / "textures"
sys.path.insert(0, str(GAME))
from gear_meshes import ARMOR_PATCH


def save(image, filename):
    output = TEXTURES / filename
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output, optimize=True)


def color_value(value, light=0):
    rgb = ImageColor.getrgb(value)
    return tuple(max(0, min(255, v + light)) for v in rgb)


def draw_player():
    """An expedition jacket, sky-blue scarf, clipped fringe and climbing gloves."""
    image = Image.new("RGBA", (64, 64))
    ink = ImageDraw.Draw(image)

    def put(x, y, rows, palette):
        for dy, row in enumerate(rows):
            for dx, marker in enumerate(row):
                if marker in palette:
                    ink.point((x + dx, y + dy), fill=palette[marker])

    head = ["ddbddbdd", "dbbbbdbd", "dbffbbff", "bffffffs",
            "fnhffnhs", "fffnfffs", "sfffffss", "sscccsss"]
    face = dict(d="#302e40", b="#634052", f="#e7ac83", n="#583e50",
                h="#eef3ef", s="#be8069", c="#a56765")
    put(8, 8, head, face)
    outfit = dict(t="#ca6148", h="#e98b65", s="#994b49", b="#454662",
                  d="#31384b", a="#80c7c0", g="#ccad76", k="#987b61")
    put(20, 20, ["aaabaaaa", "taaaaash", "htaabssh", "httbbssh",
                 "httbtsst", "httbtssh", "htbbtssh", "hbgkbbsh",
                 "ttbbtssh", "htbbtssh", "bbbbbbbb", "dddbdddd"], outfit)
    arm = ["htts","htts","hths","htts","htts","htts","aaaa","abbb",
           "kgkb","kggb","kggb","bkkb"]
    leg = ["bbbb","dbbb","dbbb","bbbb","bbdb","dbbb","dbbb","bbbb",
           "kkbk","ggkk","kkkk","dddd"]
    for x, y in ((44,20), (36,52)):
        put(x,y,arm,outfit)
    for x,y in ((4,20),(20,52)):
        put(x,y,leg,outfit)
    # Large separate patches for the first-person cuff, sleeve and knuckles.
    for box,base in (((0,34,10,47),"#c36650"),((12,34,19,40),"#719591"),
                     ((23,34,32,43),"#936f52")):
        x0,y0,x1,y1=box
        for y in range(y0,y1+1):
            for x in range(x0,x1+1):
                tone=-12 if x in (x0,x1) else 7 if (x + 3*y)%11 < 2 else 0
                ink.point((x,y),fill=color_value(base,tone))
        ink.line((x0,y0,x1,y0),fill=color_value(base,21))
    ink.line((13,37,18,37),fill="#d7a767")
    ink.rectangle((28,35,30,36),fill="#c39466")
    save(image,"player/hand.png")


MATERIALS = {"iron":"#8195a3", "gold":"#dda04f", "diamond":"#438ca2",
             "chainmail":"#71848a", "leather":"#d7c6a9"}


def draw_armor(material, base, number, overlay=False):
    image = Image.new("RGBA",(64,32))
    ink = ImageDraw.Draw(image)
    for name,(x,y,w,h) in ARMOR_PATCH.items():
        for j in range(h):
            for i in range(w):
                edge = i in (0,w-1) or j in (0,h-1)
                if i in (0,w-1) and j in (0,h-1):
                    continue
                if name == "helmet" and j >= h//2 and 2 <= i < w-2:
                    continue
                if overlay:
                    if i in (1,w-2) and j % 4 == 1:
                        ink.point((x+i,y+j),fill="#dfb980")
                    continue
                if material == "chainmail" and not edge and (i+2*j)%5==0:
                    continue
                light = -35 if edge else 12 * (((i//2 + j//3)%3)-1)
                if name in ("chestplate","sleeve") and j == (h//2+i//4)%h:
                    light = 30
                if number == 2 and (j+1)%5==0:
                    light -= 12
                ink.point((x+i,y+j),fill=color_value(base,light))
        if not overlay and name in ("helmet","chestplate","waist"):
            ix,iy=x+w//2,y+max(1,h//4)
            ink.line((ix-1,iy,ix+1,iy),fill=color_value(base,48))
            ink.point((ix,iy+1),fill=color_value(base,-48))
    suffix = "_overlay" if overlay else ""
    save(image, f"armor/{material}_layer_{number}{suffix}.png")


def draw_projectiles():
    dart = Image.new("RGB",(32,16))
    pen = ImageDraw.Draw(dart)
    for x0,x1,base in ((0,9,"#a97c4a"),(10,20,"#7da7a6"),(21,31,"#db7554")):
        for x in range(x0,x1+1):
            for y in range(16):
                stripe = (x + y//4) % 7
                pen.point((x,y), fill=color_value(base, (14 if stripe==0 else -16 if stripe in (3,6) else 1)))
    save(dart,"projectiles/arrow.png")
    glow = Image.new("RGB",(32,32))
    p = ImageDraw.Draw(glow)
    for y in range(32):
        for x in range(32):
            d = abs((x%16)-7) + abs((y%16)-7)
            p.point((x,y), fill=("#f8ffe5" if d<3 else "#b1edd7" if d<7 else
                                 "#9c87cf" if d%4 < 2 else "#6c6d9d"))
    save(glow,"projectiles/shulker_bullet.png")


ROLE_COLORS = {"armorer":"#6c8ba2","butcher":"#c75d55","cartographer":"#709696",
               "cleric":"#886a9b","farmer":"#6d955b","fisherman":"#4e8d9f",
               "fletcher":"#a46856","leatherworker":"#a87d54","librarian":"#864d67",
               "mason":"#81958c","nitwit":"#9d8b63","shepherd":"#a48298",
               "toolsmith":"#526f83","weaponsmith":"#887265"}


def draw_professions():
    """Give each guild a different work jacket on the game's original rig."""
    from mob_blueprints import BLUEPRINT_BY_KEY
    blueprint = BLUEPRINT_BY_KEY["villager"]
    # This base is authored by generate_original_characters.py in this edition.
    with Image.open(TEXTURES / "mobs" / "villager.png") as original:
        original.load()
        for role, base in ROLE_COLORS.items():
            outfit = original.copy().convert("RGBA")
            ink = ImageDraw.Draw(outfit)
            for cell, body in enumerate(blueprint.parts):
                if not any(k in body.name for k in ("body","robe","torso","arm","tunic","apron","coat","shoulder")):
                    continue
                x,y = cell % 8 * 8, cell // 8 * 8
                for j in range(8):
                    for i in range(8):
                        seam = i in (1,6) and (j%3==0)
                        shade = (15 if seam else -10 if j in (0,7) else 6 if (i+j*2)%7==0 else 0)
                        ink.point((x+i,y+j), fill=color_value(base,shade))
                ink.line((x+1,y+5,x+6,y+5), fill="#53464a")
                ink.point((x+5,y+5),fill="#ecc277")
            save(outfit, f"villagers/{role}.png")


def main():
    draw_player()
    draw_projectiles()
    for material,base in MATERIALS.items():
        for layer in (1,2):
            draw_armor(material,base,layer)
            if material=="leather":
                draw_armor(material,base,layer,overlay=True)
    draw_professions()


if __name__ == "__main__":
    main()
