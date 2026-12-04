"""Generate Voxel Clone terrain art from scratch. Uses Pillow; consumes no image files.

The slot list is the material-ID interface shared with the mesher. Pixel art uses
a small palette per material and a fixed seed per name so reruns are identical.
"""
from pathlib import Path
import hashlib
import json
import math
import random

from PIL import Image, ImageColor, ImageDraw

from terrain_fixtures import paint_fixture
from terrain_realms import paint_realm


SCRIPTS = Path(__file__).resolve().parent
TEXTURES = SCRIPTS.parent / 'Exports/VoxelCloneIOS/GameProject/assets/textures'
SIZE = 16
GRID = 16


def palette(*values):
    return [ImageColor.getrgb('#' + value) + (255,) for value in values]


def canvas(pal):
    image = Image.new('RGBA', (SIZE, SIZE), pal[1])
    return image, ImageDraw.Draw(image)


def point_wrap(image, x, y, ink):
    image.putpixel((x % SIZE, y % SIZE), ink)


def sample_seed(name):
    key = hashlib.sha256(('voxel-terrain-release/' + name).encode()).digest()
    return random.Random(int.from_bytes(key[:8], 'big'))


def flecks(image, rng, colors, count, lengths=(1, 1, 2)):
    for _ in range(count):
        x, y = rng.randrange(SIZE), rng.randrange(SIZE)
        ink = rng.choice(colors)
        for k in range(rng.choice(lengths)):
            point_wrap(image, x + k, y, ink)


def leaf_canopy(rng, pal):
    """Overlapping scaly, small pointed clusters, plus sparse glints."""
    image, _ = canvas(pal)
    for row in range(-1, 5):
        stagger = (row % 2) * 2
        for column in range(-1, 5):
            x = column * 4 + stagger
            y = row * 4 + rng.choice((-1, 0, 0, 1))
            fill = rng.choice(pal[1:4])
            for yy, width in enumerate((2, 4, 3, 1)):
                for xx in range(width):
                    point_wrap(image, x + xx - width // 2, y + yy, fill if yy != 3 else pal[0])
            point_wrap(image, x, y, pal[4])
            if rng.randrange(3) == 0:
                point_wrap(image, x+1, y+1, pal[3])
    return image


def meadow(rng):
    pal = palette('437350','6c9854','76a459','89af5d','adbf69')
    image, _ = canvas(pal)
    flecks(image, rng, pal[1:4], 85, (1, 2, 3))
    for _ in range(13):
        x, y = rng.randrange(16), rng.randrange(16)
        for dx, dy, color in [(0, 0, 0),(1, 0, 0),(2,-1, 2),(3,-2, 3),(0,-1,3)]:
            point_wrap(image, x+dx, y+dy, pal[color])
    flecks(image,rng,[pal[4]],4)
    return image


def sediment(rng, pal, large=False):
    image, _ = canvas(pal)
    flecks(image, rng, pal[1:4], 85)
    for _ in range(12 if large else 22):
        x, y = rng.randrange(16), rng.randrange(16)
        w = rng.choice((2,3,4)) if large else rng.choice((1,1,2))
        for dx in range(w):
            point_wrap(image, x+dx, y, pal[0])
            point_wrap(image, x+dx-1, y-1, pal[3])
        if large:
            point_wrap(image, x+w-1, y-2, pal[2])
    return image


def strata(rng, pal):
    image, _ = canvas(pal)
    bounds = [1,5,11]
    for y in range(16):
        for x in range(16):
            lift = round(1.0 * math.sin(2*math.pi*x/16) + 0.6*math.cos(4*math.pi*x/16))
            delta = (y-lift)%16
            value = (2 if delta<5 else 1) if delta not in bounds else (3 if delta==11 else 0)
            image.putpixel((x,y), pal[value])
    flecks(image,rng,pal[1:4],20)
    return image


def cobbles(rng, moss=False):
    pal = palette('3d4d55','536268','697574','89928a','a3aa96')
    seeds = []
    for row in range(3):
        for col in range(3):
            seeds.append(((2+col*5+(row%2)*2+rng.randint(-1,1))%16, (2+row*5+rng.randint(-1,1))%16,rng.randrange(1,3)))
    image, _ = canvas(pal)
    for y in range(16):
        for x in range(16):
            distances=[]
            for sx,sy,light in seeds:
                dx = (x-sx+8)%16-8
                dy = (y-sy+8)%16-8
                distances.append((dx*dx+dy*dy*.8,dx,dy,light))
            distances.sort()
            d,dx,dy,level = distances[0]
            gap = distances[1][0]-d
            if gap<2.8:
                level=0
            elif gap<9 and dx+dy<0:
                level=4
            elif dx+1.5*dy<0:
                level+=1
            image.putpixel((x,y),pal[level])
    if moss:
        grow_moss(image,rng)
    return image


def grow_moss(image,rng):
    green = palette('335a46','52744e','739353','95aa5d')
    for _ in range(7):
        x, y = rng.randrange(16), rng.randrange(16)
        for dy,w in enumerate((2,4,3)):
            for dx in range(w):
                point_wrap(image,x+dx-dy%2,y+dy,green[rng.choice((0,1,2))])
        point_wrap(image,x,y,green[3])


def brickwork(rng, pal):
    image,_ = canvas(pal)
    for y in range(16):
        row = y//4
        for x in range(16):
            column=(x+row*4)%8
            if y%4==3 or column==7:
                color=0
            elif y%4==0:
                color=3 if column<5 else 2
            elif column==0:
                color=2
            else:
                color=1 if (x+y)%11 else 2
            image.putpixel((x,y),pal[color])
    return image


def timber(name,rng):
    pal = palette('694131','996240','b57e4f','cc9a67','e6bd84')
    if 'spruce' in name:
        pal=palette('514235','786345','99805b','b69e6e','cbb587')
    elif 'dark' in name:
        pal=palette('433238','63483d','805948','9e7255','b88d64')
    elif 'birch' in name:
        pal=palette('786657','aa956c','c5b18a','deca98','eedcaf')
    image, draw = canvas(pal)
    if name.endswith('_top'):
        for y in range(16):
            for x in range(16):
                r=math.hypot((x-6)*1.12,y-8)
                edge=min(x,15-x,y,15-y)
                v=(0 if edge==0 else 1 if edge==1 else 2 if int(r*1.1)%3==0 else 3)
                image.putpixel((x,y),pal[v])
        draw.line((6,7,9,10),pal[4])
    elif 'planks' in name:
        for i in range(4):
            y=4*i
            draw.rectangle((0,y,15,y+2),pal[2+i%2])
            draw.line((0,y+3,15,y+3),pal[0])
            joint=(i*5+2)%16
            draw.line((joint,y,joint,y+2),pal[1])
            for _ in range(2):
                start=rng.randrange(16)
                for k in range(rng.randint(2,5)):
                    point_wrap(image,start+k,y+1,pal[3-i%2])
    else:
        for y in range(16):
            for x in range(16):
                wave=round(.9*math.sin(2*math.pi*(y+(x//4)*2)/16))
                grain=(x+wave)%5
                image.putpixel((x,y),pal[(0,1,3,2,1)[grain]])
        flecks(image,rng,pal[1:3],12)
    return image


def weave(name):
    tones={
        'wool':('a5a19a','d1ccaf','e6e2ca','f6edce'),
        'red_wool':('974f5c','b95c69','da7a72','e99b81'),
        'black_wool':('30313b','45414d','5a5660','766c74'),
        'green_wool':('3c635c','597e65','7a9a77','96af88'),
        'blue_wool':('435d77','587c93','759bab','92b7b9')}
    pal=palette(*tones[name])
    image,_=canvas(pal)
    for y in range(16):
        for x in range(16):
            v=(1,2,1,0)[(x+y)%4]
            if ((x-y)%8==0) and v!=0:
                v=3
            image.putpixel((x,y),pal[v])
    return image


def metallic(pal,rng):
    image,draw=canvas(pal)
    draw.rectangle((0,0,15,15),fill=pal[2])
    draw.line((0,15,0,0,15,0),fill=pal[3])
    draw.line((1,15,15,15,15,1),fill=pal[0])
    draw.polygon(((2,10),(10,2),(13,2),(2,13)),fill=pal[3])
    for x,y in ((2,2),(13,2),(2,13),(13,13)):
        draw.point((x,y),fill=pal[1])
    return image


def cutout(name,rng):
    image=Image.new('RGBA',(16,16));d=ImageDraw.Draw(image)
    if name in ('glass','magenta_stained_glass','glass_pane_top'):
        border,light=(('98659c','f8c7e9') if name.startswith('magenta') else ('8bbebd','e1ffff'))
        if name=='glass_pane_top':
            d.rectangle((0,0,15,15), fill='#699c9e')
        elif name.startswith('magenta'):
            d.rectangle((0,0,15,15), fill=(154,74,157,86))
        d.rectangle((0,0,15,15),outline='#'+border)
        d.line((2,6,6,2),fill='#'+light)
        d.line((9,13,13,9),fill='#'+light)
        if name=='glass_pane_top':
            d.line((0,7,15,7),fill='#'+border)
    elif name=='poppy':
        d.line((6,15,9,6),fill='#447151',width=2)
        d.line((7,13,3,10),fill='#6b9b57',width=2)
        d.line((9,10,12,8),fill='#78aa66',width=2)
        d.polygon(((4,4),(7,2),(9,3),(12,1),(14,4),(12,7),(9,8),(6,7)),fill='#c75b58')
        d.line((5,4,7,3),fill='#ffb187',width=2)
        d.rectangle((9,5,10,6),fill='#563d44')
    else:
        for start,end in [((0,2),(15,13)),((3,0),(12,15)),((0,14),(15,1)),((0,8),(15,6))]:
            d.line([start,end],fill='#dfdcd2')
        d.line([(3,5),(7,3),(12,5),(13,9),(9,11),(4,10),(3,5)],fill='#bfc9bf')
        d.line([(6,6),(9,5),(11,7),(8,9),(6,8),(6,6)],fill='#e8e7da')
    return image


def cactus(name,rng):
    pal=palette('365c4e','548263','71a06b','92b37d','c4ca91')
    image,draw=canvas(pal)
    if name.endswith('side'):
        for x in range(16):
            draw.line((x,0,x,15),fill=pal[(0,1,2,3)[x%4]])
        for i in range(5):
            x,y=rng.randrange(16),rng.randrange(16)
            draw.point((x,y),fill=pal[4])
    else:
        for y in range(16):
            for x in range(16):
                level=int((abs(x-7.5)+abs(y-7.5))//2)%3 +1
                image.putpixel((x,y),pal[level])
        draw.rectangle((7,7,8,8),fill=pal[4])
    return image


def pumpkin(name,rng):
    pal=palette('8d513a','b56337','d28042','e79c50','f4b65d')
    image,draw=canvas(pal)
    for x in range(16):
        draw.line((x,0,x,15),fill=pal[(1,2,3,2,0)[x%5]])
    if name=='pumpkin_top':
        draw.ellipse((4,4,11,11),fill=pal[1]);draw.rectangle((6,5,8,9),fill='#677149')
    elif name=='jack_o_lantern':
        draw.polygon(((2,6),(5,5),(6,6),(4,8)),fill='#ffe090')
        draw.polygon(((9,6),(13,5),(12,8),(10,8)),fill='#ffe090')
        draw.line([(3,11),(6,12),(8,11),(10,12),(13,10)],fill='#ffda78',width=2)
    return image


def water(rng):
    pal=palette('2d6680','387c91','4694a2','65aaab','8fc5ba')
    image,draw=canvas(pal)
    for y in range(16):
        for x in range(16):
            wave=y+round(1.1*math.sin(x*math.tau/16)+.8*math.sin((x+y)*math.tau/8))
            ink=pal[(2,2,1,1,0,2,3,2)[wave%8]]
            image.putpixel((x,y),ink)
    flecks(image,rng,[pal[3],pal[4]],7,(2,3))
    return image


SOILS={
    'dirt':('664739','895e45','a37651','ba8c62'),
    'path':('876e4b','b19663','c5ad7c','d7c08b'),
    'farmland':('493b35','624839','7a5a40','996c4b'),
    'sand':('b99c6b','d6bd86','e2cb94','f2dfa7'),
    'clay':('737f87','97a1a0','aab1ab','bac0b7'),
    'terracotta':('9f614f','b7775f','c88a6d','d79878'),
    'snow':('c2d7d4','dae7df','e3eee6','f4f6e8'),
    'gravel':('655e61','857c78','9e9184','b3a493'),
    'packed_mud':('65503d','917651','a2885f','b79a6f')}

STONES={
    'stone':('627275','7e8987','919a8f','a5ab9e'),
    'smooth_stone':('7e8886','99a09a','a3aaa1','afb5a8'),
    'bedrock':('36474c','4b585b','5b6661','6c7470'),
    'sandstone':('b29972','c9b18a','dcc79b','e9d7ab')}

MASONRY={
    'brick':('795449','ad6555','c07b61','da9871'),
    'stone_bricks':('53656a','798786','919d95','abb4a5'),
    'mossy_stone_bricks':('53656a','798786','919d95','abb4a5'),
    'cracked_stone_bricks':('53656a','798786','919d95','abb4a5'),
    'sandstone_bricks':('907f63','baa37d','cdb68e','e0cd9d')}

MINERALS={
    'iron':('725546','a57f69','c79c84','e6bea4'),
    'diamond':('2f7882','4a9ea0','73c8bd','ade5d6'),
    'gold':('977547','bc9250','e0b766','f3d982'),
    'emerald':('3b7564','589d7a','81bf8d','bde8a9'),
    'coal':('30333e','434650','535963','687074')}


def surface(name,rng):
    if name=='grass_top':
        return meadow(rng)
    if name=='grass_side':
        image=sediment(rng,palette(*SOILS['dirt']))
        turf=meadow(rng)
        for x in range(16):
            h=3+round(math.sin(x*math.tau/8))+rng.randrange(2)
            for y in range(h):
                image.putpixel((x,y),turf.getpixel((x,y)))
            image.putpixel((x,h),(82,94,58,255))
        return image
    if name in SOILS:
        image=sediment(rng,palette(*SOILS[name]),large=name=='gravel')
        if name=='farmland':
            draw=ImageDraw.Draw(image)
            for x in range(0,16,4):
                draw.line((x,0,x,15),fill='#513a30')
        return image
    if name in STONES:
        pal=palette(*STONES[name])
        return strata(rng,pal) if name in ('bedrock','sandstone') else sediment(rng,pal)
    if name in ('cobblestone','mossy_cobble'):
        return cobbles(rng,moss=name.startswith('mossy'))
    if name in MASONRY:
        image=brickwork(rng,palette(*MASONRY[name]))
        if name.startswith('mossy'):
            grow_moss(image,rng)
        if name.startswith('cracked'):
            ImageDraw.Draw(image).line([(10,0),(8,3),(10,5),(9,7),(12,9)],fill='#596568')
        return image
    if name in ('leaves','dark_leaves','spruce_leaves'):
        colors={'leaves':('385e46','507e50','649254','7da25c','9bb46b'),
                'dark_leaves':('344e48','47694e','5a7953','6d8b5e','92a268'),
                'spruce_leaves':('315352','466a5d','56816b','6b9477','8aac88')}
        return leaf_canopy(rng,palette(*colors[name]))
    if 'log_' in name or 'planks' in name:
        return timber(name,rng)
    if name.endswith('wool'):
        return weave(name)
    if name in ('glass','glass_pane_top','magenta_stained_glass','poppy','cobweb'):
        return cutout(name,rng)
    if name.startswith('cactus'):
        return cactus(name,rng)
    if name.startswith('pumpkin') or name=='jack_o_lantern':
        return pumpkin(name,rng)
    if name=='water':
        return water(rng)
    mineral=name.split('_')[0]
    if mineral in MINERALS:
        pal=palette(*MINERALS[mineral])
        if name.endswith('_block'):
            return metallic(pal,rng)
        if name.endswith('_ore'):
            image=sediment(rng,palette(*STONES['stone']))
            # Three little crystal prisms, each built from a lit and shaded face.
            for x,y in [(4,9),(10,4),(12,12)]:
                x+=rng.randrange(-1,2)
                y+=rng.randrange(-1,2)
                d=ImageDraw.Draw(image)
                d.polygon(((x-1,y),(x+1,y-2),(x+2,y-1),(x+1,y+1),(x-1,y+2)),fill=pal[1])
                d.line((x-1,y,x+1,y-2),fill=pal[3])
                d.point((x,y),fill=pal[2])
            return image
    raise ValueError(f'No artist assigned for tile {name}')


def material(name, variant=''):
    rng=sample_seed(name+variant)
    for painter in (paint_fixture,paint_realm,surface):
        tile=painter(name,rng)
        if tile is not None:
            if tile.mode!='RGBA' or tile.size!=(16,16):
                raise ValueError(f'{name} has unexpected image format')
            return tile
    raise ValueError(name)


def save_cracks(folder):
    # A growing radial fracture. Small cracks connect before larger branches.
    arms=[[(6,8),(5,7),(5,5),(4,4),(4,2),(2,1),(2,0)],
          [(7,8),(9,7),(10,7),(11,6),(12,4),(13,5),(15,3)],
          [(7,9),(8,11),(8,12),(10,14),(9,15)],
          [(6,9),(5,10),(4,10),(3,12),(1,12),(0,14)]]
    branches=[[(5,5),(7,4),(8,2)],[(11,6),(12,7),(14,7)],
              [(3,12),(3,14),(4,15)],[(8,12),(6,13),(5,15)]]
    for stage in range(10):
        image=Image.new('RGBA',(16,16)); draw=ImageDraw.Draw(image)
        for i,arm in enumerate(arms):
            count=2+int((len(arm)-2)*stage/9)
            if stage==0 and i>1:
                continue
            draw.line(arm[:count],fill=(51,47,51,200))
        if stage>=4:
            for branch in branches[:stage-3]:
                draw.line(branch[:2 if stage<8 else 3], fill=(59,50,53,172))
        if stage>=8:
            draw.rectangle((6,8,7,9),fill=(34,33,38,235))
        image.save(folder/f'destroy_stage_{stage}.png')


def main():
    slots=json.loads((SCRIPTS/'terrain_tile_slots.json').read_text())
    tiles=slots['tiles']
    if len(tiles)!=250 or len(set(tiles))!=len(tiles):
        raise ValueError('Unexpected terrain slot list')
    for folder in ('tiles','blocks','breaking'):
        (TEXTURES/folder).mkdir(parents=True,exist_ok=True)
    atlas=Image.new('RGBA',(SIZE*GRID,SIZE*GRID))
    generated={}
    for i,name in enumerate(tiles):
        tile=material(name)
        generated[name]=tile
        tile.save(TEXTURES/'tiles'/f'{name}.png')
        atlas.paste(tile,((i%GRID)*SIZE,(i//GRID)*SIZE))
    atlas.save(TEXTURES/'block_atlas.png')
    aliases={'dark_oak_log_top':'dark_log_top','hay_block_top':'hay_top'}
    for name in slots['block_sprites']:
        if name=='lantern_animated':
            image=Image.new('RGBA',(16,48))
            for i in range(3):
                frame=generated['lantern'].copy()
                # Vary warm highlights, leaving the metal holder unchanged.
                for y in range(16):
                    for x in range(16):
                        red,green,blue,a=frame.getpixel((x,y))
                        if red>green and green>blue and red>=180:
                            frame.putpixel((x,y),(red,min(255,green+i*9),min(255,blue+i*7),a))
                image.paste(frame,(0,16*i))
        else:
            image=generated[aliases.get(name,name)]
        image.save(TEXTURES/'blocks'/f'{name}.png')
    save_cracks(TEXTURES/'breaking')
    metadata={'atlas':'block_atlas.png','atlas_sha256':hashlib.sha256((TEXTURES/'block_atlas.png').read_bytes()).hexdigest(),
              'tile_size':SIZE,'atlas_grid':[GRID,GRID],'used_tiles':len(tiles),
              'unused_slots':list(range(len(tiles),GRID*GRID)),
              'tiles':dict(enumerate(tiles)),
              'source':{'type':'original-procedural','generator':'scripts/generate_terrain_art.py'}}
    (TEXTURES/'block_manifest.json').write_text(json.dumps(metadata,indent=2)+'\n')


if __name__=='__main__':
    main()
