"""The five brand lanes, as styles the studio can choose.

A lane is identity, not geometry. It brings a face, a colour, a handle, a
palette and a motion signature; the caption band, the ink target, the bed and
the fades come from caption_spec.json for every lane, exactly as for every
style, so a lane cannot reintroduce a size or a hard bed. That rule is written
in lanes.json too, next to the data, so the next person meets it before they
edit anything.
"""

import json
from dataclasses import replace
from pathlib import Path

import styles

LANES_PATH = Path(__file__).resolve().parent / "lanes.json"


def _ass(hex_colour: str) -> str:
    """#RRGGBB to ASS &HAABBGGRR, opaque. The pipeline speaks ASS everywhere."""
    h = (hex_colour or "").strip().lstrip("#")
    if len(h) != 6:
        return "&H00FFFFFF"
    return "&H00%s%s%s" % (h[4:6].upper(), h[2:4].upper(), h[0:2].upper())


def load_lanes() -> dict:
    return json.loads(LANES_PATH.read_text(encoding="utf-8"))


def lane_styles() -> tuple:
    bundle = load_lanes()
    out = []
    for lane in bundle["lanes"]:
        base = styles.get_style(lane["base_style"])
        cap = lane["caption"]
        caption = replace(
            base.caption,
            font_arabic=cap["face"],
            colour=_ass(cap["colour_hex"]),
            bold=bool(cap["weight"] >= 700),
        )
        colour_language = (
            ", colour language: ground %s, one accent %s, one accent colour per frame"
            % (lane["ground"], lane["accent"])
        )
        out.append(
            replace(
                base,
                id=lane["id"],
                label=lane["name_ar"],
                prompt_pattern=base.prompt_pattern + colour_language,
                negative=base.negative + ", no second accent colour, no rainbow palette",
                caption=caption,
                never="one accent colour per frame, no second colour, no team or league colour",
                palette=tuple(p["hex"] for p in lane["palette"])[:4],
            )
        )
    return tuple(out)


def install() -> None:
    """Add the lanes to the studio's style and face tables, once."""
    fresh = tuple(s for s in lane_styles() if s.id not in {x.id for x in styles.STYLES})
    if not fresh:
        return
    styles.STYLES = styles.STYLES + fresh
    bundle = {lane["id"]: lane for lane in load_lanes()["lanes"]}
    for style in fresh:
        styles.BY_ID[style.id] = style
        # The face comes from the lane, not from the base style's own face: the
        # caption path reads the face by style id, so the lane has to own one.
        styles.FACES[style.id] = dict(family=bundle[style.id]["caption"]["face"], bold=False)


install()
