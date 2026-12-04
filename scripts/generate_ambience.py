"""Generate the public edition's sound bank, flames and sky with no input media.

Run with Python and Pillow. Audio uses mono, 16-bit PCM WAV. Pixel artwork is
constructed on small grids for nearest-neighbour rendering in the game.
"""
from array import array
import math
from pathlib import Path
import random
import sys
import wave
import zlib

from PIL import Image, ImageDraw

GAME = Path(__file__).resolve().parents[1] / "Exports" / "VoxelCloneIOS" / "GameProject"
sys.path.insert(0, str(GAME))
sys.dont_write_bytecode = True
import settings

RATE = 16000
TAU = math.tau


def write_wav(path, samples):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = array("h", (round(24000 * max(-1, min(1, x))) for x in samples))
    if sys.byteorder == "big":
        data.byteswap()
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        stream.writeframes(data.tobytes())


def soundtrack(steps, notes, beat):
    """Ring two strings together at each sparse note; tuck a soft bass below."""
    note_count = len(steps)
    length = round(RATE * beat * note_count)
    for i in range(length):
        t = i / RATE
        step = int(t / beat)
        age = t - step * beat
        sample = 0
        for offset in range(3):
            degree = steps[(step - offset) % note_count]
            if degree < 0:
                continue
            elapsed = age + offset * beat
            fundamental = notes[degree]
            phase = TAU * elapsed * fundamental
            # A small pitch spread separates the plucked line and its echo.
            bell = math.sin(phase) + .28 * math.sin(phase * 2.013) + .11 * math.sin(phase * 3.008)
            sample += .25 * bell * min(1, elapsed / .025) * math.exp(-elapsed / .72)
        bass_phase = TAU * t * notes[0] / 2
        bass = .12 * math.sin(bass_phase) * (.7 + .3 * math.cos(TAU * step / note_count))
        edge = min(1, t / .14, (length - i) / (RATE * .14))
        yield edge * (sample + bass)


SCORES = {
    # Each dimension has its own pitch set, phrasing, and rest pattern.
    "overworld": ((0, -1, 2, 1, -1, 3, 5, -1, 4, 2, -1, 1), (174, 218, 262, 291, 349, 392), .86),
    "nether": ((0, -1, -1, 1, 0, -1, 3, 2, -1, -1), (90, 119, 142, 171), .92),
    "mist": ((1, -1, 3, -1, 0, 2, -1, 4, -1, 1), (158, 177, 229, 265, 333), 1.01),
    "ember": ((0, 2, -1, 1, 4, -1, 2, -1, 3, 1, -1, -1), (110, 131, 165, 185, 218), .59),
    "end": ((3, -1, -1, 0, 2, -1, -1, 4, 1, -1), (144, 182, 232, 273, 354), 1.18),
    "dragon": ((0, 0, 2, -1, 1, 4, 2, -1, 3, 0, 1, 2), (104, 139, 158, 184, 209), .50),
}

SOUND_SHAPES = {
    # duration, initial pitch ratio, final ratio, noise mix
    "ambient": (.47, 1.00, 1.20, .09), "hurt": (.18, 1.85, .90, .28),
    "death": (.57, 1.40, .40, .22), "attack": (.27, .80, 1.90, .31),
    "growl": (.54, .58, .69, .35), "open": (.19, .62, 1.60, .12),
    "close": (.18, 1.60, .62, .20), "step": (.09, .89, .38, .44),
    "shoot": (.25, 2.20, .80, .16), "teleport": (.52, .69, 3.40, .04),
    "trade": (.30, 1.45, 2.18, .04), "yes": (.20, 1.08, 1.82, .04),
    "no": (.20, 1.52, .84, .04), "explode": (.70, .91, .25, .75),
    "flap": (.28, .52, .61, .65), "flying": (.50, .72, 1.04, .63),
    "pop": (.11, 1.65, .35, .29), "primed": (.72, .79, 1.15, .53),
    "break": (.23, 2.29, .45, .55), "in": (.26, 1.15, 2.15, .01),
    "out": (.22, 1.54, .88, .01), "spawn": (.58, .68, 2.83, .11),
    "fill": (.28, .86, 2.11, .04), "stare": (.59, 1.01, 1.09, .02),
    "throw": (.19, 1.80, .40, .26), "eat": (.22, 1.48, .73, .40),
    "hit": (.12, 1.45, .47, .28), "hurt_closed": (.15, 1.88, 1.12, .17),
}


def effect(key):
    source, action = key.split(".")
    duration, first, last, airy = SOUND_SHAPES[action]
    source_id = zlib.crc32(source.encode())
    rng = random.Random(zlib.crc32(key.encode()))
    freq = 135 + (source_id % 301)
    if action in {"explode", "growl", "flap"} or source in {"lava", "ender_dragon", "iron_golem"}:
        freq *= .49
    harmonic = 1.4 + (source_id % 39) / 26
    phase = smoke = 0
    for i in range(round(duration * RATE)):
        u = i / (duration * RATE)
        pitch = first + (last - first) * u
        phase += TAU * freq * pitch / RATE
        smoke = .64 * smoke + .36 * rng.uniform(-1, 1)
        voice = math.sin(phase + .58 * math.sin(harmonic * phase))
        envelope = min(1, u / .075) * (1 - u)**1.4
        yield .66 * envelope * ((1 - airy) * voice + 1.6 * airy * smoke)


def flames(root):
    """Render a loop of pixel flames with open space around each moving tongue."""
    palettes = {
        "fire": ((195, 59, 50), (239, 98, 49), (255, 174, 60), (255, 227, 148)),
        "soul_fire": ((48, 114, 174), (48, 159, 192), (85, 217, 200), (197, 249, 216)),
    }
    # Root positions are separated even where two fire planes cross. Each
    # centreline bends with height so the animated tips lead the wider belly.
    for family, colors in palettes.items():
        cool = family == "soul_fire"
        for layer in range(2):
            out = root / "effects" / f"{family}_{layer}"
            out.mkdir(parents=True, exist_ok=True)
            for frame in range(32):
                angle = TAU * frame / 32
                image = Image.new("RGBA", (16, 16))
                draw = ImageDraw.Draw(image)
                for tongue, root_x in enumerate((2.3, 7.7, 13.1)):
                    beat = angle + (0.8 if cool else 0) + layer * 1.65 + tongue * 2.3
                    baseline = (8.6, 12.8, 9.4)[(tongue + layer) % 3]
                    height = baseline + 1.6 * math.sin(beat) + 0.6 * math.sin(2 * beat)
                    for y in range(16):
                        u = (15.5 - y) / height
                        if u >= 1:
                            continue
                        curl = math.sin(beat - 5.7 * u) + 0.4 * math.sin(2 * beat - 8 * u)
                        centre = root_x + 0.3 * math.cos(beat) + u * 1.5 * curl
                        radius = 0.35 + (1 - u) * (1.0 + 1.6 * math.sin(math.pi * u))
                        for x in range(max(0, math.ceil(centre - radius)),
                                       min(16, math.floor(centre + radius) + 1)):
                            side = (x - centre) / radius
                            # Fork the crown. The small clear slit curls with
                            # the flame and leaves the hot core visible below.
                            slit = 0.32 * math.sin(beat - 4.5 * u)
                            if 0.48 < u < 0.78 and abs(side - slit) < 0.21:
                                continue
                            heat = (1 - abs(side + 0.12)) * (1 - u)
                            tone = 3 if heat > 0.62 else 2 if heat > 0.34 else 1 if heat > 0.12 else 0
                            opacity = round(86 + 169 * min(1, max(0, heat) / 0.39))
                            draw.point((x, y), fill=(*colors[tone], opacity))
                # Embers rise, appearing and fading between cycles. At the
                # phase wrap each ember is hidden, keeping the loop continuous.
                for k, root_x in enumerate((3, 12)):
                    age = (frame / 32 + 0.44 * k + 0.23 * layer + 0.12 * cool) % 1
                    if 0.12 < age < 0.85:
                        x = round(root_x + 1.35 * math.sin(TAU * age + k + layer))
                        y = round(8 - 7 * age)
                        intensity = math.sin(math.pi * (age - 0.12) / 0.73)
                        opacity = round(62 + 135 * intensity)
                        draw.point((x, y), fill=(*colors[2 if age < 0.6 else 0], opacity))
                image.save(out / f"frame_{frame:02d}.png")


def sky_and_objects(root):
    env, obj = root / "environment", root / "objects"
    env.mkdir(parents=True, exist_ok=True)
    obj.mkdir(parents=True, exist_ok=True)
    sky = Image.new("RGB", (128,128))
    rng = random.Random(8012)
    for y in range(128):
        for x in range(128):
            cloud = .5 + .5 * math.sin(TAU*y/128 + .8*math.sin(TAU*x/128))
            sky.putpixel((x,y),(round(11+14*cloud), round(20+13*cloud), round(48+22*cloud)))
    stars=ImageDraw.Draw(sky)
    for _ in range(190):
        x,y=rng.randrange(128),rng.randrange(128)
        stars.point((x,y),fill=rng.choice(("#adaad8","#6caea4","#f6d69d")))
    sky.save(env / "end_sky.png")
    for name,size in {"end_portal":(256,256),"end_crystal":(128,64),"end_crystal_beam":(16,256),"end_gateway_beam":(16,16),"elytra":(64,32)}.items():
        w,h=size
        palette = ("#1e2d50","#40517c","#6086a0","#9cd9bc") if name != "elytra" else ("#253e44","#526a69","#89aca2","#ebbe71")
        image=Image.new("RGBA",size,palette[0])
        draw=ImageDraw.Draw(image)
        # Interlocking diamond chevrons repeat along beams and wing panels.
        for y in range(-8,h+8,8):
            for x in range(-8,w+8,8):
                offset=4*((y//8)%2)
                cx=x+offset
                draw.polygon(((cx,y),(cx+4,y+4),(cx,y+8),(cx-4,y+4)), fill=palette[1])
                draw.line(((cx-3,y+4),(cx,y+1),(cx+2,y+3)), fill=palette[2])
                if rng.random()<.30:
                    draw.point((cx,y+4), fill=palette[3])
        image.save(obj / f"{name}.png")


if __name__ == "__main__":
    for key, (steps, notes, beat) in SCORES.items():
        write_wav(settings.AUDIO_DIR / f"{key}_ambient.wav", soundtrack(steps, notes, beat))
    for key, path in settings.SOUND_EFFECT_PATHS.items():
        write_wav(path, effect(key))
    flames(settings.TEXTURE_DIR)
    sky_and_objects(settings.TEXTURE_DIR)
