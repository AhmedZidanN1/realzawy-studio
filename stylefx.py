"""Make the look, do not hope for it.

The free image provider draws the subject but ignores the style suffix: ask it
for anime and it hands back a photograph, whichever way the prompt is ordered.
So the look is applied here, after generation, as a deterministic treatment
built from the style's own palette. Same input, same output, every frame of
every reel.
"""

from pathlib import Path


def _palette(style, extra=("#101014", "#F4F1EA")):
    from PIL import ImageColor

    return [ImageColor.getrgb(c) for c in tuple(style.palette) + tuple(extra)]


def _smooth(img, radius=3):
    from PIL import ImageFilter

    out = img.filter(ImageFilter.MedianFilter(radius))
    return out.filter(ImageFilter.GaussianBlur(radius * 0.45))


def _flatten(img, levels=5):
    step = 255 / (levels - 1)
    return img.point(lambda v: int(round(v / step) * step))


def _snap(img, cols, strength=0.62):
    """Keep the picture's own tones, pull its colours toward the style palette.
    A hard palette swap speckles gradients; a partial snap keeps them smooth."""
    from PIL import Image

    small = img.copy()
    small.thumbnail((140, 140))
    q = small.convert("P", palette=Image.Palette.ADAPTIVE, colors=12).convert("RGB")
    mapping = {}

    def nearest(c):
        best, dist = cols[0], 10 ** 9
        for sc in cols:
            d = (c[0] - sc[0]) ** 2 + (c[1] - sc[1]) ** 2 + (c[2] - sc[2]) ** 2
            if d < dist:
                best, dist = sc, d
        return tuple(int(round(c[i] * (1 - strength) + best[i] * strength)) for i in range(3))

    for c in q.getdata():
        if c not in mapping:
            mapping[c] = nearest(c)
    px = img.load()
    w, h = img.size
    for y in range(h):
        for x in range(w):
            c = px[x, y]
            m = mapping.get(c)
            if m is None:
                m = nearest(c)
                mapping[c] = m
            px[x, y] = m
    return img


def _edges(img, threshold=42):
    from PIL import ImageFilter

    g = img.convert("L").filter(ImageFilter.FIND_EDGES)
    g = g.filter(ImageFilter.MaxFilter(3))
    return g.point(lambda v: 255 if v > threshold else 0)


def _ink(img, edges, alpha=0.5, colour=(20, 18, 24)):
    from PIL import Image

    layer = Image.new("RGB", img.size, colour)
    mask = edges.point(lambda v: int(v * alpha))
    return Image.composite(layer, img, mask)


def anime(img):
    base = _smooth(img, 5)
    out = _snap(base, _palette(_S, ("#1A1A24", "#FFF3DC")), 0.70)
    out = _flatten(out, 6)
    return _ink(out, _edges(base), 0.30, (26, 22, 30))


def papercut(img):
    from PIL import ImageFilter

    base = _smooth(img, 7)
    out = _snap(base, _palette(_S, ("#2A2018", "#F3E7D3")), 0.75)
    out = _flatten(out, 4)
    out = _ink(out, _edges(base, 36), 0.55, (46, 34, 24))
    return out.filter(ImageFilter.SMOOTH)


def watercolour(img):
    base = _smooth(img, 9)
    out = _snap(base, _palette(_S, ("#FFFFFF", "#EFE6D6")), 0.55)
    return _flatten(out, 7)


def comic(img):
    base = _smooth(img, 5)
    out = _snap(base, _palette(_S, ("#111111", "#FFFFFF", "#E23B3B")), 0.80)
    out = _flatten(out, 4)
    return _ink(out, _edges(base), 0.75, (10, 10, 10))


def flat(img):
    base = _smooth(img, 7)
    out = _snap(base, _palette(_S, ("#FFFFFF",)), 0.85)
    return _flatten(out, 4)


_TREATMENTS = {
    "anime": anime,
    "papercut": papercut,
    "watercolour": watercolour,
    "comic": comic,
    "biscouta": flat,
    "kinetic-type": flat,
}

_S = None


def has_treatment(style) -> bool:
    return getattr(style, "id", "") in _TREATMENTS


def stylize(path, style) -> bool:
    """Apply the style's treatment in place. Returns True if anything changed."""
    global _S
    fn = _TREATMENTS.get(getattr(style, "id", ""))
    if fn is None:
        return False
    from PIL import Image

    _S = style
    p = Path(path)
    with Image.open(p) as im:
        out = fn(im.convert("RGB"))
    out.save(p, format="PNG")
    return True
