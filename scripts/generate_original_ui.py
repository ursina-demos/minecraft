"""Draw the public edition's inventory panels, HUD symbols and cursor with Pillow.

The slot rectangles mirror the camera-space hit boxes in GameProject/ui.py.
All colors, contours and decorative details are drawn here with no source image.
"""
from pathlib import Path
from PIL import Image, ImageDraw

TEXTURES = Path(__file__).resolve().parents[1] / "Exports/VoxelCloneIOS/GameProject/assets/textures"
PAPER = "#cddbc9"
INK = "#263c43"
SLOT = "#52676a"
RIM = "#344b51"
AQUA = "#97d9bd"
GOLD = "#ffcc70"


def blank(size):
    return Image.new("RGBA", size, (0, 0, 0, 0))


def publish(image, directory, name):
    folder = TEXTURES / directory
    folder.mkdir(parents=True, exist_ok=True)
    image.save(folder / (name + ".png"), optimize=True)


def bezel(draw, left, top, width, height, face, edge):
    x, y = left + width - 1, top + height - 1
    draw.polygon([(left + 2, top), (x - 2, top), (x, top + 2), (x, y - 2),
                  (x - 2, y), (left + 2, y), (left, y - 2), (left, top + 2)],
                 fill=face, outline=edge)


def slot(draw, x, y):
    bezel(draw, x, y, 18, 18, SLOT, RIM)
    draw.line((x + 3, y + 15, x + 7, y + 15), fill="#738a86")


def grid(draw, x, y, cols, rows):
    for row in range(rows):
        for col in range(cols):
            slot(draw, x + col * 18, y + row * 18)


def arrow(draw, x, y, width, height, color):
    middle = y + height // 2
    tail = x + width - 1 - height // 2
    draw.polygon([(x, middle - 1), (tail, middle - 1), (tail, y),
                  (x + width - 1, middle), (tail, y + height - 1),
                  (tail, middle + 2), (x, middle + 2)], fill=color)


def panels():
    for name in ("inventory", "crafting_table", "furnace", "chest", "shulker_box", "villager"):
        chest = name == "chest"
        trade = name == "villager"
        width, height = (276 if trade else 176), (168 if chest else 166)
        canvas = blank((176, 168) if chest else (512 if trade else 256, 256))
        draw = ImageDraw.Draw(canvas)
        bezel(draw, 0, 0, width, height, PAPER, INK)
        draw.line((3, 2, width - 4, 2), fill="#edf2d8")
        draw.line((width - 26, height - 4, width - 6, height - 4), fill="#829d91")
        left = 107 if trade else 7
        grid(draw, left, 84 if chest else 83, 9, 3)
        grid(draw, left, 142 if chest else 141, 9, 1)
        if name == "inventory":
            grid(draw, 7, 7, 1, 4)
            bezel(draw, 25, 7, 51, 72, INK, RIM)
            grid(draw, 97, 17, 2, 2)
            arrow(draw, 137, 31, 12, 9, RIM)
            slot(draw, 153, 27)
        elif name == "crafting_table":
            grid(draw, 29, 16, 3, 3)
            arrow(draw, 91, 38, 21, 10, RIM)
            slot(draw, 123, 34)
        elif name == "furnace":
            slot(draw, 55, 16)
            slot(draw, 55, 52)
            arrow(draw, 79, 37, 24, 10, "#9cb2a3")
            slot(draw, 115, 34)
        elif trade:
            bezel(draw, 4, 16, 98, 144, "#829a92", RIM)
            for x in (135, 161, 219):
                slot(draw, x, 36)
            arrow(draw, 187, 41, 18, 9, RIM)
        else:
            grid(draw, 7, 17, 9, 3)
        publish(canvas, "gui", name)


def hud_meter(kind, state):
    canvas = blank((9, 9))
    draw = ImageDraw.Draw(canvas)
    if kind == "heart":
        outer = [(0,2),(2,0),(4,2),(6,0),(8,2),(8,4),(4,8),(0,4)]
        inner = [(1,2),(2,1),(4,3),(6,1),(7,2),(7,4),(4,7),(1,4)]
        lit, high = "#eb765e", "#ffe4a9"
    else:
        outer = [(0,1),(4,0),(8,1),(7,5),(4,8),(1,5)]
        inner = [(1,2),(4,1),(7,2),(6,5),(4,7),(2,5)]
        lit, high = "#8bcdd1", "#f0e7bb"
    draw.polygon(outer, fill="#223339")
    draw.polygon(inner, fill="#516063")
    if state != "empty":
        fill = blank(canvas.size)
        brush = ImageDraw.Draw(fill)
        brush.polygon(inner, fill=lit)
        brush.line((2,2,2,4), fill=high)
        brush.point((3,3), fill=high)
        if state == "half":
            fill = fill.crop((0,0,4,9))
        canvas.alpha_composite(fill, (0,0))
    return canvas


def hud():
    for kind in ("heart", "armor"):
        for state in ("empty", "half", "full"):
            publish(hud_meter(kind, state), "ui", f"{kind}_{state}")
    cursor = blank((32,32))
    d = ImageDraw.Draw(cursor)
    for x1,y1,x2,y2 in [(4,15,10,16),(21,15,27,16),(15,4,16,10),(15,21,16,27),
                        (15,15,16,16)]:
        d.rectangle((x1-1,y1-1,x2+1,y2+1),fill=(28,42,45,215))
        d.rectangle((x1,y1,x2,y2),fill=(249,246,209,255))
    publish(cursor, "ui", "rpi_crosshair")
    pennant = blank((48,48))
    d = ImageDraw.Draw(pennant)
    d.rectangle((8,5,12,44), fill="#49595a")
    d.rectangle((9,6,11,43), fill="#edcf93")
    d.polygon([(12,6),(40,12),(30,18),(38,23),(12,32)], fill="#684569", outline=INK)
    d.polygon([(12,7),(39,12),(29,17),(12,22)], fill="#966398")
    d.polygon([(21,12),(26,16),(21,21),(17,17)], fill=GOLD)
    publish(pennant, "ui", "end_city_banner_icon")


def equipment_placeholders():
    shapes = {
        "helmet": [(2,11),(2,7),(5,3),(10,3),(13,6),(13,11),(10,12),(10,8),(5,8),(5,12)],
        "chestplate": [(1,5),(4,2),(7,4),(9,4),(12,2),(15,5),(13,8),(12,8),(12,14),(4,14),(4,8),(3,8)],
        "leggings": [(3,2),(12,2),(12,14),(9,14),(8,8),(7,8),(6,14),(3,14)],
        "boots": [(3,4),(6,4),(6,12),(0,12),(1,9),(3,9)],
    }
    for name, outline in shapes.items():
        art = blank((16,16))
        d = ImageDraw.Draw(art)
        d.polygon(outline,fill="#74908e",outline="#a1b6ab")
        if name == "boots":
            d.polygon([(x+8,y) for x,y in outline],fill="#74908e",outline="#a1b6ab")
        publish(art,"gui",f"armor_slot_{name}")


def widgets():
    tile = blank((18,18))
    slot(ImageDraw.Draw(tile),0,0)
    publish(tile,"gui","slot")
    for layer,color in [("back","#ffd676"),("front","#f5f4bc")]:
        art = blank((24,24))
        d = ImageDraw.Draw(art)
        for x,sx in [(1,1),(22,-1)]:
            for y,sy in [(1,1),(22,-1)]:
                d.line([(x+5*sx,y),(x,y),(x,y+5*sy)],fill=color,width=2)
        publish(art,"gui","slot_highlight_"+layer)
    equipment_placeholders()
    for name,face in [("offer",SLOT),("offer_highlighted","#3b726e"),("offer_disabled","#696f70")]:
        art = blank((88,20))
        d = ImageDraw.Draw(art)
        bezel(d,0,0,88,20,face,RIM)
        d.line((2,4,2,15), fill=GOLD if "highlighted" in name else "#9cb2aa")
        publish(art,"gui","merchant_"+name)
    for name,face in [("scrollbar",AQUA),("scrollbar_disabled","#8b9b99")]:
        art = blank((6,27))
        d = ImageDraw.Draw(art)
        bezel(d,0,0,6,27,face,RIM)
        for y in (11,14,17):
            d.line((2,y,3,y),fill=RIM)
        publish(art,"gui","merchant_"+name)
    for name,(w,h),paint in [("merchant_trade_arrow",(10,9),GOLD),
                               ("furnace_burn_progress",(24,16),"#db733d")]:
        art=blank((w,h))
        arrow(ImageDraw.Draw(art),0,2,w,h-4,paint)
        publish(art,"gui",name)
    sold = blank((28,21))
    d = ImageDraw.Draw(sold)
    bezel(d,7,3,14,15,"#895047",INK)
    d.line((10,7,17,14),fill="#ffe4a1",width=2)
    d.line((10,14,17,7),fill="#ffe4a1",width=2)
    publish(sold,"gui","merchant_out_of_stock")
    flame = blank((14,14))
    d = ImageDraw.Draw(flame)
    d.polygon([(1,9),(4,5),(5,7),(9,0),(9,5),(12,4),(13,9),(10,13),(4,13)],
              fill="#f3a347",outline="#884939")
    d.polygon([(5,10),(8,6),(9,8),(11,8),(9,12),(6,12)], fill="#fff1a7")
    publish(flame,"gui","furnace_lit_progress")


def victory():
    toast = blank((160,32))
    d = ImageDraw.Draw(toast)
    bezel(d,0,0,160,32,INK,AQUA)
    d.rectangle((2,5,3,26),fill=GOLD)
    d.line((28,5,28,26),fill="#516d70")
    publish(toast,"gui","advancement_toast")
    medal=blank((64,64))
    d=ImageDraw.Draw(medal)
    d.polygon([(16,6),(48,6),(43,26),(21,26)], fill="#527e80", outline=INK)
    d.polygon([(32,15),(49,24),(49,42),(32,53),(15,42),(15,24)], fill="#cf7f49",outline=INK)
    d.polygon([(32,19),(45,27),(45,40),(32,48),(19,40),(19,27)], fill=GOLD)
    d.polygon([(32,23),(36,32),(43,32),(36,36),(32,45),(28,36),(21,32),(28,32)],fill=INK)
    publish(medal,"gui","dragon_victory_icon")
    # Keep text readable through a transparent center and darkened outer edges.
    art=blank((256,256))
    art.putdata([(17,30,38,min(200, int(200 * max(abs(x-127.5),abs(y-127.5))**3 / 127.5**3)))
                 for y in range(256) for x in range(256)])
    publish(art,"gui","credits_vignette")


if __name__ == "__main__":
    panels()
    hud()
    widgets()
    victory()
