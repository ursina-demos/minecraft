"""Original wall pennant and dragon mask for the floating cities."""
from functools import lru_cache

from end_block_models import box_part, model_quads

END_CITY_DECOR_TILE_NAMES = tuple(f"end_city_decor_{index:02d}" for index in range(20))
END_CITY_BANNER_ICON_FILE = "ui/end_city_banner_icon.png"

_CLOTH, _MEDAL, _SCALES, _BRASS = END_CITY_DECOR_TILE_NAMES[:4]
# A woven shield pennant and its hanging rod. Saved facing zero looks south.
_PENNANT = (
    box_part((1, 13, 1, 15, 15, 3), "birch_planks"),
    box_part((3, 7, 1, 13, 13, 2), _CLOTH),
    box_part((4, 5, 1, 12, 7, 2), _CLOTH),
    box_part((6, 3, 1, 10, 5, 2), _CLOTH),
    box_part((7, 1, 1, 9, 3, 2), _CLOTH),
    box_part((6, 9, 2, 10, 11, 2.5), _MEDAL),
    box_part((7, 8, 2, 9, 12, 2.5), _MEDAL),
)
# A turquoise ceremonial mask with bright inset eyes and two raised horns.
_MASK = (
    box_part((2, 3, 0, 14, 12, 5), _SCALES),
    box_part((4, 4, 5, 12, 8, 10), _SCALES),
    box_part((5, 3, 5, 11, 4, 9), _BRASS),
    box_part((5, 10, 5, 7, 11, 6), _MEDAL),
    box_part((9, 10, 5, 11, 11, 6), _MEDAL),
    box_part((1, 10, 0, 3, 14, 3), _BRASS),
    box_part((0, 14, 0, 2, 16, 2), _BRASS),
    box_part((13, 10, 0, 15, 14, 3), _BRASS),
    box_part((14, 14, 0, 16, 16, 2), _BRASS),
)
_MODELS = {"magenta_wall_banner": _PENNANT, "dragon_wall_head": _MASK}
NATIVE_CITY_DECOR_SHAPES = frozenset(_MODELS)


@lru_cache(maxsize=8)
def end_city_decor_model_quads(shape, yaw=0):
    return model_quads(shape, yaw=yaw, models=_MODELS)


def end_city_banner_icon(atlas):
    """Use the same original inventory icon on desktop and the web."""
    from pathlib import Path
    from PIL import Image
    path = Path(__file__).parent / "assets" / "textures" / END_CITY_BANNER_ICON_FILE
    with Image.open(path) as icon:
        return icon.convert("RGBA")
