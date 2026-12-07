import math
import os
import json
import subprocess
import shutil
import httpx
from pathlib import Path
from router import FreeTierRouter
from styles import Style, build_visual_prompt, caption_spec, face_of, get_style
from stylefx import has_treatment, stylize
from primitives import (
    english_visual_prompt,
    drawn_scene,
    has_person,
    no_person_guard,
    wants_person,
    generate_image_asset,
    generate_video_clip,
    generate_tts_audio,
    generate_music_bed,
    has_arabic,
    interpolate_fps_if_needed,
    probe_media,
    run_cmd,
    translate_to_english,
)

ASPECT_PRESETS = {
    # 720-class masters. A 1080p xfade stitch on a 512MB free instance gets the
    # container OOM-killed partway through; 720p cuts the frame buffers to less
    # than half and is what Instagram/TikTok re-encode to anyway.
    "9:16": (720, 1280),
    "16:9": (1280, 720),
    "1:1": (720, 720),
    "4:5": (720, 900),
}



NEAR_DUPLICATE_DIFF = 0.10


def _frame_diff(a_path, b_path) -> float:
    """Mean absolute difference of two frames: 0.0 identical, 1.0 opposite.

    Picture only. The caption band is cropped away before the comparison,
    because two shots are not made different by the words over them and a
    caption change between them would otherwise hide how alike they are.
    """
    from PIL import Image

    def gray(path):
        return Image.open(path).convert("L").tobytes()

    a, b = gray(a_path), gray(b_path)
    return sum(abs(x - y) for x, y in zip(a, b)) / (255.0 * len(a))


async def clip_pair_difference(prev_clip, next_clip, tmp_dir) -> float:
    """Difference between the last frame of one clip and the first of the next."""
    shots = []
    for i, (clip, tail) in enumerate(((prev_clip, True), (next_clip, False))):
        out = tmp_dir / ("pairdiff_%d.png" % i)
        seek = ["-sseof", "-0.20"] if tail else ["-ss", "0"]
        await run_cmd(
            [
                "ffmpeg", "-y", *seek, "-i", str(clip), "-frames:v", "1",
                "-vf", "crop=iw:trunc(ih*0.70/2)*2:0:0,scale=64:80", str(out),
            ]
        )
        shots.append(out)
    return _frame_diff(shots[0], shots[1])

def subtitle_font_name() -> str:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    ]
    for c in candidates:
        if Path(c).exists():
            if "DejaVu" in c:
                return "DejaVu Sans"
            return "Noto Sans"
    return "Sans"


def _ass_time(seconds: float) -> str:
    cs = int(round(max(0.0, seconds) * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    sec, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{sec:02d}.{cs:02d}"


def _is_arabic(text: str) -> bool:
    return any(
        "\u0600" <= ch <= "\u06ff" or "\u0750" <= ch <= "\u077f" or "\ufb50" <= ch <= "\ufdff"
        for ch in text
    )


def caption_font_name(arabic: bool) -> str:
    """A face that belongs in a frame, not a fallback terminal font."""
    if arabic:
        for path, family in (
            ("/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf", "Noto Sans Arabic"),
            ("/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf", "Noto Naskh Arabic"),
            ("/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf", "Noto Sans Arabic"),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVu Sans"),
        ):
            if Path(path).exists():
                return family
        return "DejaVu Sans"
    for path, family in (
        ("/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf", "Noto Sans"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVu Sans"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVu Sans"),
    ):
        if Path(path).exists():
            return family
    return "Sans"


def _font_file(name: str) -> str | None:
    try:
        out = subprocess.run(
            ["fc-match", "-f", "%{file}", name], capture_output=True, text=True, timeout=8
        ).stdout.strip()
        return out or None
    except Exception:
        return None


def _wrap(text: str, font, max_w: int) -> list[str]:
    words = text.split()
    lines, cur = [], ""
    for w in words:
        probe = (cur + " " + w).strip()
        if font.getlength(probe) <= max_w or not cur:
            cur = probe
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _band_luma(img_path: Path, x0: int, y0: int, x1: int, y1: int) -> tuple[float, float]:
    """Mean and spread of brightness in the exact box the caption will sit in -
    the pixels under the type, not a full-width strip that the type only partly
    covers."""
    try:
        from PIL import Image, ImageStat

        im = Image.open(img_path).convert("L")
        w, h = im.size
        strip = im.crop((max(0, x0), max(0, y0), min(w, x1), min(h, y1)))
        st = ImageStat.Stat(strip)
        return st.mean[0] / 255.0, st.stddev[0] / 255.0
    except Exception:
        return 0.35, 0.12


def write_ass(
    scenes: list[dict],
    ass_path: str,
    width: int,
    height: int,
    style: Style | None = None,
    assets_dir: Path | None = None,
):
    """Captions as a type treatment owned by the style: the style sets size,
    weight, tracking, colour, height, fade and rise. Nothing is drawn over the
    subject: the block is measured first, shrunk until it fits the safe width,
    kept inside its band, and only given a scrim where the frame under it is
    too bright or too busy to read against."""
    style = style or get_style("cinematic")
    cap = style.caption
    # The style's own display face and weight decide the type, not a shared one.
    face = face_of(style.id)
    if face:
        from dataclasses import replace as _replace

        cap = _replace(
            cap,
            font_arabic=face["family"],
            font_latin=face["family"],
            bold=bool(face["bold"]),
        )
    side = int(round(width * 0.085))
    avail = width - side * 2
    # The fallback reads the same spec as the plate path, so a style cannot opt
    # out of the band: same ink target, same bottom line, no stroke, no rise.
    _spec = caption_spec()
    _target_ink = max(8, int(round(height * _spec["ink_height_ratio"])))
    base_size = max(12, int(round(_target_ink / 0.88)))
    y = int(round(height * _spec["ink_bottom_ratio"]))
    rise = 0
    outline = 0
    shadow = max(1, int(round(_spec["shadow_offset_px"] * height / 1920.0)))
    shadow_blur = max(1, int(round(_spec["shadow_blur_px"] * height / 1920.0)))

    head = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: RZ,{cap.font_arabic},{base_size},{cap.colour},{cap.colour},{cap.outline_colour},"
        f"&H78000000,{-1 if cap.bold else 0},0,0,0,100,100,0,0,1,{outline},{shadow},2,"
        f"{side},{side},{height - y},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    # One size for the whole reel: fit every caption first, then take the
    # smallest that fits, so the type does not jump between shots.
    items: list[dict] = []
    cursor = 0.0
    reel_size = base_size
    for sc in scenes:
        dur = float(sc.get("effective_duration", sc.get("duration", 3.0)))
        text = (sc.get("subtitle") or sc.get("narration") or "").strip()
        item = {"sc": sc, "dur": dur, "text": text, "start": cursor}
        cursor += dur
        if not text:
            items.append(item)
            continue
        arabic = _is_arabic(text)
        font_name = cap.font_arabic if arabic else cap.font_latin
        fpath = _font_file(font_name) or _font_file(cap.font_arabic)
        size = base_size
        wrapped = [text]
        if fpath:
            from PIL import ImageFont

            font = ImageFont.truetype(fpath, size)
            wrapped = _wrap(text, font, avail)
            widest = max(font.getlength(w) for w in wrapped)
            # The fallback obeys the band like every other caption path. The size
            # is the spec's and it does not come down; a line that will not sit
            # inside the frame at that size is refused by name. This used to walk
            # the size down by two until the line fitted and then clamp the whole
            # reel to it, which is how a reel came out with captions at 57 percent
            # of the band and nothing in the log to say why.
            if widest > avail or len(wrapped) > cap.max_lines:
                raise RuntimeError(
                    _caption_refusal(
                        text, int(round(widest)), avail, width, size, font_name,
                        getattr(style, "id", ""),
                        "the subtitle fallback cannot fit it at the band size",
                    )
                )
        item.update({"arabic": arabic, "font_name": font_name, "size": size, "wrapped": wrapped})
        items.append(item)

    lines: list[str] = []
    boxes: list[dict] = []
    for item in items:
        sc, dur, text, start = item["sc"], item["dur"], item["text"], item["start"]
        if text:
            size = reel_size
            fpath = _font_file(item["font_name"]) or _font_file(cap.font_arabic)
            wrapped = item["wrapped"]
            if fpath:
                from PIL import ImageFont

                font = ImageFont.truetype(fpath, size)
                wrapped = _wrap(text, font, avail)
                if len(wrapped) > cap.max_lines:
                    wrapped = wrapped[: cap.max_lines]
            line_ratio = 1.30
            if fpath:
                try:
                    from PIL import ImageFont

                    asc, desc = ImageFont.truetype(fpath, size).getmetrics()
                    if asc + desc:
                        line_ratio = (asc + desc) / float(size)
                except Exception:
                    pass
            block_h = int(round(size * line_ratio * max(1, len(wrapped))))
            top_band = cap.second_band_ratio > 0
            top, bottom = (y, y + block_h) if top_band else (y - block_h, y)
            boxes.append(
                {
                    "shot": sc.get("id"),
                    "start": start,
                    "end": start + dur,
                    "top": top,
                    "bottom": bottom,
                    "left": side,
                    "right": width - side,
                    "lines": len(wrapped),
                    "size": size,
                }
            )
            # Legibility belongs to the caption bed, one mechanism for the whole
            # reel. A border that grows with the font size was a second opinion
            # that nothing in the file could show you.
            fade_ms = int(round(_spec["fade_in_frames"] * 1000 / 30.0))
            fsp = 0.0 if item["arabic"] else cap.tracking
            two_band = cap.second_band_ratio > 0 and len(wrapped) > 1
            second_word = ""
            if cap.second_band_ratio > 0:
                # The measured look puts a single gold word on its own band
                # under the title. Split it off rather than squeezing it in.
                words = text.split()
                if len(words) > 1:
                    second_word = words[-1]
                    wrapped = _wrap(" ".join(words[:-1]), font, avail) if fpath else wrapped
                    if len(wrapped) > cap.max_lines:
                        wrapped = wrapped[: cap.max_lines]
            x = int(width / 2)
            border_style = 1
            bord = outline
            anchor = 8 if top_band else 2
            tags = (
                "{\\an%d\\pos(%d,%d)\\fad(%d,%d)\\fn%s\\fs%d\\fsp%s"
                "\\bord0\\shad%s\\blur%s\\b%d}"
                % (anchor, x, y, fade_ms, fade_ms, item["font_name"], size,
                   fsp, shadow, shadow_blur, border_style)
            )
            body = "\\N".join(wrapped)
            lines.append(
                f"Dialogue: 0,{_ass_time(start)},{_ass_time(start + dur)},RZ,,0,0,0,,{tags}{body}"
            )
            if second_word:
                y2 = int(round(height * cap.second_band_ratio))
                colour = cap.second_colour or cap.colour
                tags2 = (
                    "{\\an8\\pos(%d,%d)\\fad(%d,%d)\\fn%s\\fs%d\\fsp0"
                    "\\bord0\\shad%s\\blur%s\\b1\\c%s}"
                    % (x, y2, fade_ms, fade_ms, item["font_name"],
                       size, shadow, shadow_blur, colour)
                )
                lines.append(
                    f"Dialogue: 1,{_ass_time(start)},{_ass_time(start + dur)},RZ,,0,0,0,,{tags2}{second_word}"
                )

    verify_caption_boxes(boxes, width, height, cap)
    Path(ass_path).write_text("\n".join(head + lines) + "\n", encoding="utf-8")
    return boxes


class _NoShaper(RuntimeError):
    """The image has no Arabic shaper. Fail loudly rather than burn boxes."""


_STUDIO_FONTS = Path("/usr/share/fonts/truetype/studio")

# Every face the studio ships, with the file that carries each weight. Resolved
# from the directory, not through fontconfig: a caption path whose correctness
# depends on which font fontconfig happened to match that morning is a reel with
# empty boxes in it that nobody notices until it is published.
_FACE_FILES = {
    ("Noto Naskh Arabic", False): "NotoNaskhArabic.ttf",
    ("Noto Naskh Arabic", True): "NotoNaskhArabic.ttf",
    ("Almarai", True): "Almarai-Bold.ttf",
    ("Cairo", True): "Cairo.ttf",
    ("Reem Kufi", True): "ReemKufi.ttf",
    ("Tajawal", True): "Tajawal-Bold.ttf",
    ("Changa", False): "Changa.ttf",
    ("El Messiri", False): "ElMessiri.ttf",
    ("Lemonada", True): "Lemonada.ttf",
    ("Amiri", True): "Amiri-Bold.ttf",
    ("Amiri", False): "Amiri-Regular.ttf",
    ("Noto Kufi Arabic", True): "NotoKufiArabic.ttf",
    # The brand-kit lanes bring their own on-video faces, at the weight the kit
    # names. Same rule as every other face: a known file, checked for coverage.
    ("IBM Plex Sans Arabic", True): "IBMPlexSansArabic.ttf",
    ("IBM Plex Sans Arabic", False): "IBMPlexSansArabic.ttf",
    ("Alexandria", True): "Alexandria.ttf",
    ("Alexandria", False): "Alexandria.ttf",
    ("Readex Pro", True): "ReadexPro.ttf",
    ("Readex Pro", False): "ReadexPro.ttf",
}

# Variable faces where the kit names a weight that is neither Regular nor Bold.
# The weight is set as an axis, not guessed from a filename.
_FACE_WEIGHT = {
    "IBM Plex Sans Arabic": 600,
    "Alexandria": 500,
    "Readex Pro": 500,
}
_FACE_VARIATION = {
    "Cairo": "Bold",
    "Reem Kufi": "Bold",
    "Changa": "Bold",
    "El Messiri": "SemiBold",
    "Lemonada": "Bold",
    "Noto Naskh Arabic": "Bold",
    "Noto Kufi Arabic": "Bold",
}
# Faces that carry Arabic completely, tried in order when the style's own face
# cannot draw a character of the line.
_COVER_FALLBACKS = ("Noto Naskh Arabic", "Amiri", "Cairo")


def _open_face(path: str, size: int, family: str = "", bold: bool = True):
    """A face at a weight. The studio ships variable files, so the weight is an
    instance of the file, not a second file: bold has to be asked for or every
    style comes out at regular."""
    from PIL import ImageFont

    font = ImageFont.truetype(path, size)
    if family in _FACE_WEIGHT:
        try:
            font.set_variation_by_axes([_FACE_WEIGHT[family]])
            return font
        except Exception:
            pass
    if family in _FACE_VARIATION:
        name = "Bold" if bold else "Regular"
        try:
            font.set_variation_by_name(name)
        except Exception:
            try:
                font.set_variation_by_axes([700 if bold else 400])
            except Exception:
                pass
    return font


def _font_covers(path: str, text: str) -> bool:
    """Does this file actually carry every character of the line? A font that is
    missing one character draws a box, silently, in the finished reel."""
    try:
        from fontTools.ttLib import TTFont

        cmap = TTFont(path, fontNumber=0, lazy=True).getBestCmap() or {}
        return all(ord(ch) in cmap for ch in text if not ch.isspace())
    except Exception:
        return True


def _ink_w(bbox) -> int:
    """The width of an ink box, from the tuple measure() returns."""
    return int(bbox[2] - bbox[0])


def _plate_mask_ink(png_path) -> int:
    """Glyph ink height taken from the plate itself: the rows that carry real
    type, alpha above 200. The plate's ink box also carries the shadow and the
    anti-aliased edge, and aiming that box at a number measured from glyph
    pixels on a finished frame is the mismatch that made the captions small.
    This measures the glyphs, which is what the contrast gate measures too."""
    try:
        import numpy as np
        from PIL import Image

        from pathlib import Path as _P

        _p = _P(str(png_path))
        _fill = _p.with_name(_p.stem + "_fill.png")
        if _fill.exists():
            a = np.asarray(Image.open(_fill).convert("L"))
        else:
            a = np.asarray(Image.open(png_path).convert("RGBA"))[:, :, 3]
        rows = np.where((a > 200).sum(axis=1) > 0)[0]
        return int(rows.max() - rows.min() + 1) if len(rows) else 0
    except Exception:
        return 0


def _frame_contrast(frame_png, box: dict, plate_png: str, inset_x: int = 0, inset_y: int = 0) -> dict:
    """Contrast between the core glyph ink and the core of whatever sits behind
    it. Both are measured inside the block's core: the box pulled in by the
    scrim's margin and feather, so the falloff never enters either side of the
    ratio. A padded line box with the feather in it reads low, about nine
    percent on the median and much worse on the worst frame, which is enough to
    pass or fail the wrong take. Core against core, always.

    Glyph pixels are the plate's alpha above 200: the type, not its shadow.
    Background is the median luminance of the non-glyph pixels in the same core.
    The scrim, when there is one, is part of that background, because the scrim
    is what the type fights."""
    import numpy as np
    from PIL import Image

    frame = np.asarray(Image.open(frame_png).convert("RGB")).astype(float)
    # The type's fill is the ink; the outline around it is not. The fill has its
    # own mask saved beside the plate, and measuring the outline instead would
    # grade the object the eye does not read as the letter.
    _fill_png = Path(str(plate_png)).with_name(Path(str(plate_png)).stem + "_fill.png")
    if _fill_png.exists():
        plate = np.asarray(Image.open(_fill_png).convert("L"))
    else:
        plate = np.asarray(Image.open(plate_png).convert("RGBA"))[:, :, 3]
    # The plate carries its own padding, so its ink is cropped to its alpha box
    # before it is laid on the frame: the box records where the ink sits on the
    # frame, not where the image starts. Without this the mask lands on the
    # background and every block reads about 1:1, which is how this was found.
    _ink = plate > 200
    _rows = np.where(_ink.any(axis=1))[0]
    _cols = np.where(_ink.any(axis=0))[0]
    if not len(_rows) or not len(_cols):
        return {"ratio": 0.0, "glyph": 0.0, "bg": 0.0, "bg_block": 0.0, "cells": [], "ring": None, "core_px": 0}
    glyph = _ink[_rows.min():_rows.max() + 1, _cols.min():_cols.max() + 1]
    # The plate image is cropped to the SAME ink box the mask was cut from. It
    # used to be taken from the plate's own top-left corner, so the mask and the
    # pixels under it were off by the plate's padding, and the black outline and
    # the shadow landed in the glyph average. That is why the gate read 0.12 for
    # a white fill of 0.90 and called a reel that measures 8.75:1 a 1.79:1
    # failure. Mask and image share one crop, always.
    _pimg = np.asarray(Image.open(plate_png).convert("RGB")).astype(float)
    plate_rgb = _pimg[_rows.min():_rows.max() + 1, _cols.min():_cols.max() + 1]
    top, left = int(box["top"]), int(box["left"])
    h, w = glyph.shape
    h = min(h, frame.shape[0] - top, plate_rgb.shape[0])
    w = min(w, frame.shape[1] - left, plate_rgb.shape[1])
    glyph = glyph[:h, :w]
    patch = frame[top:top + h, left:left + w]
    plate_rgb = plate_rgb[:h, :w]
    # the core: what is left after the margin and the feather are taken off
    if inset_y or inset_x:
        if h > 2 * inset_y + 4 and w > 2 * inset_x + 4:
            glyph = glyph[inset_y:h - inset_y, inset_x:w - inset_x]
            patch = patch[inset_y:h - inset_y, inset_x:w - inset_x]
            plate_rgb = plate_rgb[inset_y:h - inset_y, inset_x:w - inset_x]
    if not glyph.any() or glyph.all():
        return {"ratio": 0.0, "glyph": 0.0, "bg": 0.0, "bg_block": 0.0, "cells": [], "ring": None, "core_px": int(glyph.size)}

    def _lum(rgb):
        c = rgb / 255.0
        c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
        return 0.2126 * c[:, :, 0] + 0.7152 * c[:, :, 1] + 0.0722 * c[:, :, 2]

    # Glyph luminance comes from the plate, not from the frame. The frame this
    # gate samples is the track before the caption plates are composited, so the
    # pixels where the type will land are still plain background: reading them
    # made glyph and background the same pixels and every block reported 1.00:1,
    # before and after the scrim. The plate's own fill is the type; the frame
    # supplies only what sits behind it.
    L = _lum(patch)
    gl = float(np.median(_lum(plate_rgb)[glyph]))
    # The block's median is not the background the type has to survive. A word
    # that straddles a sunlit patch can sit half on light ten times the median,
    # pass on the dark half, and read as nothing on the other half. So the
    # background is measured under the ink in cells, and the floor judges the
    # worst cell: three columns by two rows over the ink box, grown vertically by
    # a third of the ink height each way so the ground just above and just below
    # the type is in the sample. The block median is still reported beside it.
    _ih, _iw = L.shape
    _pad = int(round(_ih * 0.35))
    _y0 = max(0, top - _pad)
    _y1 = min(frame.shape[0], top + _ih + _pad)
    _band = _lum(frame[_y0:_y1, left:left + _iw])
    _cells = []
    for _ci in range(3):
        _x0 = int(round(_iw * _ci / 3.0))
        _x1 = int(round(_iw * (_ci + 1) / 3.0))
        for _ri in range(2):
            _b0 = int(round(_band.shape[0] * _ri / 2.0))
            _b1 = int(round(_band.shape[0] * (_ri + 1) / 2.0))
            _cell = _band[_b0:_b1, _x0:_x1]
            if _cell.size:
                _cells.append(round(float(np.median(_cell)), 4))
    bg_block = float(np.median(L[~glyph]))
    bg = max(_cells) if _cells else bg_block
    ratio = (max(gl, bg) + 0.05) / (min(gl, bg) + 0.05)
    # The frame just outside the block, same columns. A scrim that landed makes
    # the block materially darker than its own ring; a scrim that did not land
    # leaves the two the same, and that is a geometry failure rather than a
    # contrast number. Measured here, on the same frame, so the two always agree.
    _ring_vals = []
    for _r0, _r1 in ((top - 26, top - 6), (top + h + 6, top + h + 26)):
        if _r0 >= 0 and _r1 <= frame.shape[0]:
            _ring_vals.append(_lum(frame[_r0:_r1, left:left + w]).ravel())
    ring = float(np.median(np.concatenate(_ring_vals))) if _ring_vals else None
    return {"ratio": round(ratio, 2), "glyph": round(gl, 3), "bg": round(bg, 3),
            "bg_block": round(bg_block, 3), "cells": _cells,
            "ring": None if ring is None else round(ring, 3), "core_px": int(glyph.size)}


def _frame_ink(frame_png, box: dict, plate_png: str) -> int:
    """Core glyph ink height as it actually landed on the finished frame: the
    frame's own bright pixels, row by row, inside the block's core. This is the
    measurement the reference was graded with, so the pair it forms with the
    plate number is like for like."""
    import numpy as np
    from PIL import Image

    frame = np.asarray(Image.open(frame_png).convert("RGB"))
    top, left = int(box["top"]), int(box["left"])
    right, bottom = int(box["right"]), int(box["bottom"])
    patch = frame[max(0, top):bottom, max(0, left):right]
    if patch.size == 0:
        return 0
    white = (patch[:, :, 0] > 225) & (patch[:, :, 1] > 225) & (patch[:, :, 2] > 225)
    rows = np.where(white.sum(axis=1) > 2)[0]
    return int(rows.max() - rows.min() + 1) if len(rows) else 0


def _scrim_plate(out_png, box: dict, width: int, height: int, alpha: float) -> dict:
    """A dark scrim confined to the text block: the block's rows and columns plus
    a small margin, feathered, nothing around individual glyphs. It is the shape
    the reference reel uses, not a drop shadow."""
    from PIL import Image, ImageDraw, ImageFilter

    pad_x, pad_y, feather = 18, 10, 12
    left = max(0, int(box["left"]) - pad_x)
    top = max(0, int(box["top"]) - pad_y)
    right = min(width, int(box["right"]) + pad_x)
    bottom = min(height, int(box["bottom"]) + pad_y)
    w, h = max(1, right - left), max(1, bottom - top)
    # The canvas carries a margin as wide as the blur. Without it the rectangle
    # fills its own canvas, the blur only softens a border that is clipped, and
    # the scrim lands as a hard-edged plate. That is exactly what happened:
    # every scrim PNG came out with one alpha value, minimum equal to maximum.
    m = feather * 2
    cw, ch = w + 2 * m, h + 2 * m
    mask = Image.new("L", (cw, ch), 0)
    ImageDraw.Draw(mask).rectangle([m, m, m + w - 1, m + h - 1], fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(feather))
    plate = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    plate.putalpha(mask.point(lambda v: int(v * alpha)))
    plate.save(out_png)
    return {"png": str(out_png), "left": left - m, "top": top - m}


def _caption_refusal(line, measured, avail, frame_w, size, face, lane, why) -> str:
    """A caption that does not fit says exactly what to change, without opening
    the code: the line, the width it measured, the width it had, the frame, the
    size, the face and the lane."""
    return (
        "caption does not fit the band: line %r measures %d px of %d px available on a "
        "%d px frame, at size %d in %s (lane %s), and %s. Rewrite the line or split it "
        "at a clause; the band size does not come down."
        % (line, measured, avail, frame_w, size, face, lane, why)
    )


def _split_at_clause(text, font, avail, rtl, measure_fn):
    """Split a line once, at the strongest clause marker whose two pieces both
    fit the band. Strongest first: a dash, a colon, an Arabic comma, then a
    Latin comma. Returns [] when no marker yields two pieces that fit, and the
    caller refuses rather than shrinking the type."""
    for marker in ("—", "–", " - ", ":", "؛", "،", ",", "…"):
        best = None
        at = text.find(marker)
        while at != -1:
            left = text[: at + len(marker)].strip()
            right = text[at + len(marker):].strip().strip("،؛,.:")
            if left and right:
                wl = _ink_w(measure_fn(left, font, rtl))
                wr = _ink_w(measure_fn(right, font, rtl))
                if wl <= avail and wr <= avail:
                    key = (abs(wl - wr), wl + wr)
                    if best is None or key < best[0]:
                        best = (key, left, right)
            at = text.find(marker, at + 1)
        if best:
            return [best[1], best[2]]
    return []


def _caption_face(text: str, family: str, bold: bool) -> tuple[str | None, str]:
    """The file that will draw this line and the family it came from."""
    tried = [(family, bold), (family, True), (family, False)]
    tried += [(fam, True) for fam in _COVER_FALLBACKS]
    for fam, weight in tried:
        fname = _FACE_FILES.get((fam, weight))
        if not fname:
            continue
        path = _STUDIO_FONTS / fname
        if path.exists() and _font_covers(str(path), text):
            return str(path), fam
    fallback = _font_file(family)
    if fallback and _font_covers(fallback, text):
        return fallback, family
    return None, family


def _rgba(colour: str) -> tuple[int, int, int, int]:
    """ASS &HAABBGGRR to an RGBA tuple, alpha inverted: ASS alpha 00 is opaque."""
    raw = (colour or "").strip().lstrip("&").lstrip("Hh")
    try:
        value = int(raw, 16)
    except Exception:
        return (255, 255, 255, 255)
    alpha = (value >> 24) & 0xFF
    blue = (value >> 16) & 0xFF
    green = (value >> 8) & 0xFF
    red = value & 0xFF
    return (red, green, blue, 255 - alpha if alpha else 255)


def _wrap_shaped(text: str, font, max_w: int, rtl: bool, shaped_len) -> list[str]:
    words = text.split()
    lines, cur = [], ""
    for word in words:
        probe = (cur + " " + word).strip()
        if shaped_len(probe, font, rtl) <= max_w or not cur:
            cur = probe
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def write_caption_pngs(
    scenes: list[dict],
    out_dir,
    width: int,
    height: int,
    style: Style | None = None,
    assets_dir: Path | None = None,
    fps: int = 30,
):
    """Captions drawn as pictures, not handed to a subtitle renderer.

    libass resolves the face through fontconfig and drops any glyph it cannot
    find, which is how a reel ships with empty boxes where the ر and the و should
    be. Here the face is a known file, every character of the line is checked
    against that file's own character map before anything is drawn, and the
    shaping and the right-to-left order come from raqm.

    The geometry is one measured band for the whole studio, not a per-style
    guess: the glyph bottom sits at 0.805 of the frame height, the type is 0.0255
    of the height (49px at 1920), one line shown whole, no stroke, and a black
    shadow at 50% behind it with a 12px blur and a 3px offset. The plate is drawn
    first, its ink measured, and the overlay is placed so that measured ink bottom
    lands on the band line. Returns the layout boxes the bed and the collision
    checks use, the plates to overlay in reel time, and the face that drew them.
    """
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, features

    if not features.check("raqm"):
        raise _NoShaper(
            "Pillow in this image has no raqm: Arabic would be drawn unshaped, so nothing is burned"
        )

    style = style or get_style("cinematic")
    cap = style.caption
    face = face_of(style.id)
    family, bold = cap.font_arabic, bool(cap.bold)
    if face:
        family, bold = face["family"], bool(face["bold"])

    spec = caption_spec()
    side = int(round(width * 0.085))
    avail = width - side * 2
    target_ink = max(8, int(round(height * spec["ink_height_ratio"])))
    band_bottom = int(round(height * spec["ink_bottom_ratio"]))
    blur = max(2, int(round(spec["shadow_blur_px"] * height / 1920.0)))
    offset = max(1, int(round(spec["shadow_offset_px"] * height / 1920.0)))
    shadow_alpha = float(spec["shadow_alpha"])
    fade_in = max(0.05, spec["fade_in_frames"] / float(max(1, fps)))
    fade_out = max(0.05, spec["fade_out_frames"] / float(max(1, fps)))

    probe_draw = ImageDraw.Draw(Image.new("L", (8, 8)))

    def shaped_len(text: str, font, rtl: bool) -> float:
        try:
            return probe_draw.textlength(
                text,
                font=font,
                direction="rtl" if rtl else "ltr",
                language="ar" if rtl else "en",
            )
        except Exception:
            return font.getlength(text)

    def measure(line: str, font, rtl: bool) -> tuple[int, int, int, int]:
        """Ink box of the shaped line, relative to its baseline start."""
        try:
            b = probe_draw.textbbox(
                (0, 0),
                line,
                font=font,
                anchor="ls",
                direction="rtl" if rtl else "ltr",
                language="ar" if rtl else "en",
            )
            return (int(round(b[0])), int(round(b[1])), int(round(b[2])), int(round(b[3])))
        except Exception:
            ascent, descent = font.getmetrics()
            return (0, -ascent, int(round(shaped_len(line, font, rtl))), descent)

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    def draw_plate(line: str, font, rtl: bool, colour: str, tag: str) -> dict:
        """One line, drawn at the band size, with the shadow the reference asks
        for and nothing else on the plate. The plate carries a bleed wide enough
        for the whole blur, so the shadow is never cut off at its own edge, and
        the ink box it reports is measured from the drawn mask rather than from
        the font's metrics."""
        b = measure(line, font, rtl)
        bleed = blur + offset + 2
        canvas_w = max(8, (b[2] - b[0]) + 2 * bleed + offset)
        canvas_h = max(8, (b[3] - b[1]) + 2 * bleed + offset)
        mask = Image.new("L", (canvas_w, canvas_h), 0)
        md = ImageDraw.Draw(mask)
        at = (bleed - b[0], bleed - b[1])
        try:
            md.text(
                at,
                line,
                font=font,
                fill=255,
                anchor="ls",
                direction="rtl" if rtl else "ltr",
                language="ar" if rtl else "en",
            )
        except Exception:
            md.text(at, line, font=font, fill=255, anchor="ls")
        ink = mask.getbbox()
        if not ink:
            raise RuntimeError(f"caption {tag} drew nothing")
        # The edge: an outline plus the tight shadow. The outline is what
        # separates the type from a bright sky, where a scrim that stays soft
        # cannot reach the floor. It is drawn into its own mask so the fill
        # keeps its own mask, because the fill is what the contrast gate
        # measures; an outline is not ink, it is what the ink sits inside.
        edge_w = max(1, int(round(target_ink * 0.06)))
        edge_mask = Image.new("L", (canvas_w, canvas_h), 0)
        ed = ImageDraw.Draw(edge_mask)
        try:
            ed.text(
                at,
                line,
                font=font,
                fill=255,
                anchor="ls",
                direction="rtl" if rtl else "ltr",
                language="ar" if rtl else "en",
                stroke_width=edge_w,
                stroke_fill=255,
            )
        except Exception:
            ed.text(at, line, font=font, fill=255, anchor="ls", stroke_width=edge_w, stroke_fill=255)
        edge_ring = ImageChops.subtract(edge_mask, mask)
        # The shadow is the edged mask, pushed down and right by the offset,
        # blurred by the blur radius and laid at half strength.
        shadow_mask = Image.new("L", (canvas_w, canvas_h), 0)
        shadow_mask.paste(edge_mask, (offset, offset))
        shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(blur))
        # The shadow separates the type from the frame, so its polarity follows
        # the type: black behind light type, white behind dark type. The
        # geometry, the blur and the strength are the spec's and do not move.
        r, g, bl, _a = _rgba(colour)
        _type_luma = 0.2126 * r + 0.7152 * g + 0.0722 * bl
        _shade = 255 if _type_luma < 128 else 0
        shadow = Image.new("RGBA", (canvas_w, canvas_h), (_shade, _shade, _shade, 0))
        shadow.putalpha(shadow_mask.point(lambda v: int(round(v * shadow_alpha))))
        edge = Image.new("RGBA", (canvas_w, canvas_h), (_shade, _shade, _shade, 255))
        edge.putalpha(edge_ring)
        paint = Image.new("RGBA", (canvas_w, canvas_h), (r, g, bl, 255))
        paint.putalpha(mask)
        plate = Image.alpha_composite(Image.alpha_composite(shadow, edge), paint)
        png_path = out_dir / f"cap_{tag}.png"
        plate.save(png_path)
        # The fill alone, saved beside the plate: the gate measures the type's
        # fill against the frame, never the outline that surrounds it.
        fill_path = out_dir / f"cap_{tag}_fill.png"
        mask.save(fill_path)
        return {
            "png": png_path,
            "fill": fill_path,
            "w": canvas_w,
            "h": canvas_h,
            "ink_top": ink[1],
            "ink_bottom": ink[3],
            "ink_left": ink[0],
            "ink_right": ink[2],
            "ink_h": ink[3] - ink[1],
            "ink_w": ink[2] - ink[0],
        }

    # One size for the whole reel, chosen so the median ink height lands on the
    # target. His own lines spread from 41 to 65 with a median of 54.5, so the
    # band is a median across the reel, not a clamp on every single line: a line
    # with descenders carries more ink than one without, and that is the face.
    _lines = []
    for _sc in scenes:
        _text = (_sc.get("subtitle") or _sc.get("narration") or "").strip()
        if not _text:
            continue
        _rtl = _is_arabic(_text)
        _fpath, _fam = _caption_face(_text, family, bold)
        if not _fpath:
            raise RuntimeError(f"no face on this image carries the caption {_text!r}")
        _line = " ".join(_text.split())
        if cap.second_band_ratio > 0:
            _w = _line.split()
            if len(_w) > 1:
                _line = " ".join(_w[:-1])
        _lines.append((_line, _rtl, _fpath, _fam))
    # The face decides its own ink-to-size ratio, so the size is solved from a
    # measurement instead of from a guess: draw the lines at a starting size,
    # read the ink that actually came out, scale the size by target over
    # measured, and repeat until the median sits on the target. The best
    # measured round is kept, so a face whose ink does not scale cleanly can
    # never leave the band worse than the first measurement found it.
    _probe_size = max(12, int(round(target_ink / 0.88)))
    _best = None
    for _round in range(5):
        _inks = []
        for _line, _rtl, _fpath, _fam in _lines:
            _f = _open_face(_fpath, _probe_size, _fam, bold)
            _p = draw_plate(_line, _f, _rtl, cap.colour, "_probe")
            _inks.append(max(1, _plate_mask_ink(_p["png"]) or _p["ink_h"]))
        _inks.sort()
        _med = _inks[len(_inks) // 2]
        _key = (abs(_med - target_ink), _probe_size)
        if _best is None or _key < _best[0]:
            _best = (_key, _probe_size, _med)
        if abs(_med - target_ink) <= 1:
            break
        _next = int(round(_probe_size * target_ink / float(max(1, _med))))
        _next = max(12, min(400, _next))
        if _next == _probe_size:
            break
        _probe_size = _next
    _k, reel_size, median_ink = _best

    boxes: list[dict] = []
    plates: list[dict] = []
    face_used = ""
    cursor = 0.0
    for index, sc in enumerate(scenes):
        dur = float(sc.get("effective_duration", sc.get("duration", 3.0)))
        start = cursor
        cursor += dur
        text = (sc.get("subtitle") or sc.get("narration") or "").strip()
        if not text:
            continue
        rtl = _is_arabic(text)
        fpath, face_family = _caption_face(text, family, bold)
        if not fpath:
            raise RuntimeError(f"no face on this image carries the caption {text!r}")
        line = " ".join(text.split())
        second_word = ""
        if cap.second_band_ratio > 0:
            words = line.split()
            if len(words) > 1:
                second_word = words[-1]
                line = " ".join(words[:-1])
        # One size for the reel, and a line either fits at that size or it does
        # not. It never shrinks to fit: a caption at 57 percent of the band is
        # what the loop that used to live here did, and every gate downstream
        # passed it. A line that is too wide splits once at a clause boundary,
        # both pieces keep the reel size, and they stack upward from the band
        # line. A single clause that still does not fit stops the render and
        # names itself, because a refused reel is cheap and a small caption is
        # not.
        line_size = reel_size
        font = _open_face(fpath, line_size, face_family, bold)
        pieces = [line]
        if _ink_w(measure(line, font, rtl)) > avail:
            pieces = _split_at_clause(line, font, avail, rtl, measure)
            if not pieces:
                raise RuntimeError(
                    _caption_refusal(line, _ink_w(measure(line, font, rtl)), avail, width,
                                     line_size, face_family, style.id,
                                     "there is no clause boundary to split at")
                )
            for _piece in pieces:
                _pw = _ink_w(measure(_piece, font, rtl))
                if _pw > avail:
                    raise RuntimeError(
                        _caption_refusal(line, _pw, avail, width, line_size, face_family,
                                         style.id, "the split piece %r is still too wide" % _piece)
                    )

        # The block grows upward, never downward: the lowest piece keeps the
        # band line at the spec's 0.805, and every piece above it sits one line
        # gap over the ink top of the piece below. The gap is the spec's, not a
        # number invented here.
        _gap = int(round(line_size * float(spec.get("line_gap_ratio", 1.30))))
        _cursor_bottom = band_bottom
        _spans = []
        for _piece in reversed(pieces):
            _f = _open_face(fpath, line_size, face_family, bold)
            _p = draw_plate(_piece, _f, rtl, cap.colour, "%s_%d_%d" % (sc.get("id"), index, len(_spans)))
            _top = _cursor_bottom - _p["ink_bottom"]
            _left = max(0, int(round(width / 2 - (_p["ink_left"] + _p["ink_right"]) / 2)))
            plates.append(
                {
                    "png": _p["png"],
                    "left": _left,
                    "top": _top,
                    "start": start,
                    "end": start + dur,
                    "rise": 0,
                    "fade": fade_in,
                    "fade_out": fade_out,
                }
            )
            _spans.append((_top + _p["ink_top"], _left + _p["ink_left"], _left + _p["ink_right"]))
            _cursor_bottom = _top + _p["ink_top"] - _gap
        boxes.append(
            {
                "shot": sc.get("id"),
                "start": start,
                "end": start + dur,
                "top": min(sp[0] for sp in _spans),
                "bottom": band_bottom,
                "left": min(sp[1] for sp in _spans),
                "right": max(sp[2] for sp in _spans),
                "lines": len(pieces),
                "size": line_size,
                "face": face_family,
            }
        )
        face_used = face_family

        if second_word:
            word_font = _open_face(fpath, reel_size, face_family, bold)
            word_plate = draw_plate(
                second_word, word_font, rtl, cap.second_colour or cap.colour,
                f"{sc.get('id')}_{index}_word",
            )
            plates.append(
                {
                    "png": word_plate["png"],
                    "left": max(
                        0,
                        int(
                            round(
                                width / 2
                                - (word_plate["ink_left"] + word_plate["ink_right"]) / 2
                            )
                        ),
                    ),
                    "top": int(round(height * cap.second_band_ratio)) - word_plate["ink_top"],
                    "start": start,
                    "end": start + dur,
                    "rise": 0,
                    "fade": fade_in,
                    "fade_out": fade_out,
                }
            )

    verify_caption_boxes(boxes, width, height, cap)
    for _b in boxes:
        _b["reel_size"] = reel_size
        _b["median_ink"] = median_ink
        _b["target_ink"] = target_ink
    return boxes, plates, face_used


def caption_bed(boxes: list[dict], width: int, height: int, assets_dir, out_path: Path) -> dict | None:
    """A caption needs something to sit on, and the band it sits on comes from the
    same numbers as the type: the measured ink box of every caption block,
    extended by the shadow's own blur and by nothing else. When the frame under
    that band is bright or busy, a soft vertical fall-off is laid inside exactly
    that band, deepest at the glyph bottom, so white type stays readable on a
    phone in daylight. Automatic, not per-piece. Returns the band it laid."""
    if not boxes:
        return None
    spec = caption_spec()
    blur = max(2, int(round(spec["shadow_blur_px"] * height / 1920.0)))
    top = max(0, min(b["top"] for b in boxes) - blur)
    bottom = min(height, max(b["bottom"] for b in boxes) + blur)
    if bottom - top < 8:
        return None
    bright, busy = 0.35, 0.12
    if assets_dir:
        try:
            from PIL import Image, ImageStat

            frame = Path(assets_dir) / f"{boxes[0]['shot']}_keyframe.png"
            if frame.exists():
                im = Image.open(frame).convert("L")
                w, h = im.size
                strip = im.crop((0, top, w, bottom))
                st = ImageStat.Stat(strip)
                bright, busy = st.mean[0] / 255.0, st.stddev[0] / 255.0
        except Exception:
            pass
    if bright < 0.45 and busy < 0.20:
        return None
    try:
        from PIL import Image

        band_h = bottom - top
        bed = Image.new("RGBA", (width, band_h), (0, 0, 0, 0))
        px = bed.load()
        peak = 132 if bright > 0.62 else 96
        feather = max(1.0, width * 0.14)
        for y in range(band_h):
            t = y / max(1, band_h - 1)
            # A bed with an edge reads as a box floating over the picture. This
            # one is zero at the first row and the last, so there is no line to
            # see: it is deepest under the type and gone by the band's ends.
            v = math.sin(math.pi * t) ** 1.2
            for x in range(width):
                edge = min(x, width - 1 - x) / feather
                hfade = 1.0 if edge >= 1.0 else edge * edge * (3 - 2 * edge)
                a = int(round(peak * v * hfade))
                if a:
                    px[x, y] = (6, 6, 10, a)
        bed.save(out_path, "PNG")
        return {"path": out_path, "top": top, "bottom": bottom}
    except Exception:
        return None


def verify_caption_boxes(boxes: list[dict], width: int, height: int, cap) -> None:
    """Refuse to burn a caption that could collide with the frame or another
    caption: every block must sit inside the safe area, below the subject band,
    above the bottom edge, and no two blocks may share a moment on screen."""
    top_limit = int(round(height * getattr(cap, "top_limit_ratio", 0.52)))
    bottom_limit = int(round(height * 0.965))
    prev_end = -1.0
    for b in boxes:
        if b["left"] < 0 or b["right"] > width:
            raise RuntimeError(f"caption {b['shot']} runs past the frame width")
        if b["top"] < top_limit:
            raise RuntimeError(
                f"caption {b['shot']} climbs into the subject band ({b['top']} < {top_limit})"
            )
        if b["bottom"] > bottom_limit:
            raise RuntimeError(
                f"caption {b['shot']} runs off the bottom edge ({b['bottom']} > {bottom_limit})"
            )
        if b["start"] < prev_end - 0.001:
            raise RuntimeError(f"caption {b['shot']} overlaps the caption before it in time")
        prev_end = b["end"]
    return None


async def plan_storyboard(
    router: FreeTierRouter,
    prompt: str,
    target_seconds: int,
    aspect: str,
    log_fn,
    style: Style | None = None,
    shots: int = 0,
) -> dict:
    style = style or get_style("cinematic")
    # The shot count is the person's call. A short reel asked for as two shots is
    # two shots, not three: being handed a different reel than the one asked for
    # reads as the studio not listening, and it is invisible in a proof render.
    if shots and int(shots) > 0:
        asked = int(shots)
        n_scenes = max(2, min(8, asked))
        if n_scenes != asked:
            await log_fn(
                "stage_shots",
                "Asked for %d shots; this reel can carry %d" % (asked, n_scenes),
                {"asked": asked, "made": n_scenes},
            )
    else:
        n_scenes = max(3, min(8, round(target_seconds / 4.5)))
        # Under nine seconds the floor of three squeezes the shots shorter than
        # the type needs; two shots carry a short reel honestly.
        if target_seconds < 9:
            n_scenes = min(n_scenes, max(2, round(target_seconds / 4.5)))
    per_dur = round(target_seconds / n_scenes, 2)

    async def _call_llm(ep):
        if ep.url.startswith("local://"):
            clauses = [c.strip() for c in prompt.replace(".", ",").split(",") if c.strip()]
            if not clauses:
                clauses = [prompt]
            # Spread the idea across the shots so no two frames repeat: split the
            # prompt into beats when it has fewer clauses than shots.
            words = " ".join(clauses).split()
            if len(clauses) >= n_scenes:
                beats = clauses[:n_scenes]
            else:
                per = max(1, round(len(words) / n_scenes))
                beats = [" ".join(words[i * per:(i + 1) * per]) for i in range(n_scenes)]
                beats = [b for b in beats if b.strip()] or clauses
                while len(beats) < n_scenes:
                    beats.append(beats[-1])
            # Word slicing leaves a beat ending on "with" or "through"; that reads
            # as a broken caption, so trim the dangling joiners.
            _dangling = {"with", "and", "of", "the", "a", "an", "in", "on", "for",
                         "to", "at", "through", "by", "into", "from"}
            cleaned_beats = []
            for b in beats:
                w = b.split()
                while len(w) > 1 and w[-1].lower().strip(",.") in _dangling:
                    w.pop()
                cleaned_beats.append(" ".join(w) if w else b)
            beats = cleaned_beats
            # The subject of every frame is the user's whole idea; only framing varies.
            # No people-framings here: a "close detail" or "portrait" prompt makes the
            # image model invent a face when the idea has no person in it.
            subject = ", ".join(clauses)
            person_words = (
                "person", "people", "man", "woman", "girl", "boy", "child", "kid",
                "portrait", "face", "character", "selfie", "dancer", "singer",
            )
            wants_people = any(w in subject.lower() for w in person_words)
            guard = "" if wants_people else ", no people, no faces, no portrait"
            shots = [
                "wide establishing shot, deep depth of field",
                "low angle street-level detail, shallow focus",
                "slow lateral tracking shot, layered foreground",
                "aerial wide shot, atmospheric haze",
                "medium shot, centered subject, rim light",
                "macro detail shot, texture and grain",
                "reflections on wet ground, bokeh highlights",
                "high angle shot, graphic composition",
            ]
            lights = [
                "dramatic chiaroscuro rim lighting",
                "cool moonlight with warm practicals",
                "neon spill and volumetric fog",
                "soft overcast key with deep shadows",
            ]
            scenes = []
            for i in range(n_scenes):
                c = beats[i % len(beats)]
                scenes.append(
                    {
                        "id": f"shot_{i+1:02d}",
                        "duration": per_dur,
                        # The look is applied after translation, so the subject the
                        # image model reads is English and the style stays locked.
                        "subject_ar": subject,
                        "framing": f"{shots[i % len(shots)]}, {lights[i % len(lights)]}{guard}",
                        "narration": c,
                        "subtitle": c[:64],
                        "motion": style.motions[i % len(style.motions)],
                        "transition": style.transitions[i % len(style.transitions)] if i > 0 else "none",
                        "trim_start": 0.0,
                        "trim_end": per_dur,
                        "speed": 1.0,
                    }
                )
            return {
                "title": prompt[:48],
                "aspect": aspect,
                "fps": 30,
                "music_prompt": f"cinematic modern score for {prompt}",
                "music_gain": 0.22,
                "voice_gain": 1.0,
                "burn_subtitles": True,
                "scenes": scenes,
            }

        token = os.getenv(ep.api_key_env, "")
        if not token:
            raise ValueError(f"Missing {ep.api_key_env}")
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        sys_msg = (
            "Return ONLY valid JSON with keys: title, music_prompt, scenes "
            "(array of {id, duration, visual_prompt, narration, subtitle, motion, transition}). "
            f"Produce {n_scenes} shots totaling ~{target_seconds}s for aspect {aspect}."
        )
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(
                ep.url,
                headers=headers,
                json={
                    "model": ep.model,
                    "messages": [
                        {"role": "system", "content": sys_msg},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.6,
                },
            )
            r.raise_for_status()
            content = r.json()["choices"][0]["message"]["content"]
            start, end = content.find("{"), content.rfind("}") + 1
            data = json.loads(content[start:end])
            for idx, sc in enumerate(data["scenes"]):
                sc.setdefault("id", f"shot_{idx+1:02d}")
                sc.setdefault("duration", per_dur)
                sc.setdefault("trim_start", 0.0)
                sc.setdefault("trim_end", float(sc["duration"]))
                sc.setdefault("speed", 1.0)
                sc.setdefault("transition", "fade" if idx > 0 else "none")
                sc.setdefault("motion", "push_in")
            data.setdefault("aspect", aspect)
            data.setdefault("fps", 30)
            data.setdefault("music_gain", 0.22)
            data.setdefault("voice_gain", 1.0)
            data.setdefault("burn_subtitles", True)
            return data

    plan, provider = await router.execute_with_failover("llm", _call_llm, log_fn)
    plan["director_provider"] = provider
    plan["style"] = style.id
    # What he asked for against what the reel can carry. The surface says the
    # difference in one line where he is looking; a clamp that only reaches the
    # log is the same defect in a smaller size.
    if shots and int(shots) > 0:
        plan["shots_asked"] = int(shots)
        plan["shots_made"] = len(plan.get("scenes") or [])
    return plan


async def render_timeline_project(
    router: FreeTierRouter,
    project_dir: Path,
    timeline: dict,
    log_fn,
    skip_generation: bool = False,
) -> dict:
    aspect = timeline.get("aspect", "9:16")
    width, height = ASPECT_PRESETS.get(aspect, (1080, 1920))
    fps = int(timeline.get("fps", 30))
    scenes = timeline["scenes"]
    style = get_style(str(timeline.get("style") or "cinematic"))

    assets_dir = project_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    rendered_clips: list[Path] = []
    voice_segments: list[Path] = []

    for _pos, sc in enumerate(scenes, start=1):
        shot_id = sc["id"]
        # Which clip of how many, said before the work rather than after it. A
        # fifteen-minute reel behind a spinner is indistinguishable from a hang.
        await log_fn(
            "progress",
            "%d of %d" % (_pos, len(scenes)),
            {"stage": "shot", "done": _pos, "total": len(scenes)},
        )
        img_path = assets_dir / f"{shot_id}_keyframe.png"
        raw_clip_path = assets_dir / f"{shot_id}_raw.mp4"
        proc_clip_path = assets_dir / f"{shot_id}_proc.mp4"
        tts_path = assets_dir / f"{shot_id}_voice.wav"

        if not skip_generation or not tts_path.exists():
            await log_fn("stage_tts", f"[{shot_id}] Synthesizing voiceover", {"shot": shot_id})
            await router.execute_with_failover(
                "tts",
                lambda ep, t=sc.get("narration", ""), p=str(tts_path): generate_tts_audio(ep, t, p),
                log_fn,
            )

        tts_info = await probe_media(str(tts_path))
        tts_dur = float(tts_info["format"].get("duration", 0.0))
        base_dur = max(
            float(sc.get("duration", 3.5)),
            tts_dur + 0.35 if (sc.get("narration") or "").strip() else 0.0,
        )
        sc["duration"] = round(base_dur, 2)

        # Arabic subject text means nothing to a free image model: it sees only the
        # English style tail and invents a picture. Translate the shot description
        # before it reaches the generator, and never send Arabic down this path.
        vp = str(sc.get("subject_ar") or sc.get("visual_prompt") or "")
        if has_arabic(vp):
            translated = await translate_to_english(vp)
            if translated:
                sc["visual_prompt"] = build_visual_prompt(
                    style, translated, str(sc.get("framing") or "")
                ) + no_person_guard(translated)
                await log_fn(
                    "stage_translate",
                    f"[{shot_id}] Shot description translated for the image model",
                    {"shot": shot_id},
                )
            else:
                sc["visual_prompt"] = build_visual_prompt(
                    style, english_visual_prompt(vp), str(sc.get("framing") or "")
                )
                await log_fn(
                    "stage_translate",
                    f"[{shot_id}] Translation unavailable; shot sent without Arabic text",
                    {"shot": shot_id},
                )
        elif sc.get("subject_ar") or sc.get("framing"):
            sc["visual_prompt"] = build_visual_prompt(
                style, vp, str(sc.get("framing") or "")
            ) + no_person_guard(vp)

        if not skip_generation or not img_path.exists():
            await log_fn("stage_image", f"[{shot_id}] Generating keyframe", {"shot": shot_id})
            _, img_prov = await router.execute_with_failover(
                "image",
                lambda ep, pr=sc["visual_prompt"], p=str(img_path): generate_image_asset(
                    ep, pr, p, width, height
                ),
                log_fn,
            )
            sc["image_provider"] = img_prov

            # The script line decides who may be in the frame. A free model will
            # drop a posed person into a river at sunset; when the line names no
            # person, a face-dominant frame is the wrong picture, so it is
            # regenerated once with a hard negative before it is accepted.
            if not wants_person(sc.get("subject_ar") or sc.get("visual_prompt") or ""):
                hit, info = has_person(img_path)
                if hit:
                    await log_fn(
                        "stage_subject",
                        f"[{shot_id}] Frame rejected: a person is in a shot whose line names none ({info})",
                        {"shot": shot_id, "check": info},
                    )
                    empty = ", empty scene, no people, no faces, no portrait, no figure"
                    candidates = [
                        sc["visual_prompt"] + empty,
                        build_visual_prompt(
                            style,
                            "wide empty view, no subject, riverside city skyline at dusk, water reflections",
                            "",
                        ) + empty,
                    ]
                    accepted = False
                    for attempt, cand in enumerate(candidates, start=2):
                        try:
                            await router.execute_with_failover(
                                "image",
                                lambda ep, pr=cand, p=str(img_path): generate_image_asset(
                                    ep, pr, p, width, height
                                ),
                                log_fn,
                            )
                        except Exception as exc:
                            await log_fn(
                                "stage_subject",
                                f"[{shot_id}] Candidate {attempt} failed to generate ({exc})",
                                {"shot": shot_id},
                            )
                            continue
                        still, info2 = has_person(img_path)
                        if not still:
                            sc["visual_prompt"] = cand
                            accepted = True
                            await log_fn(
                                "stage_subject",
                                f"[{shot_id}] Candidate {attempt} accepted: no person detected ({info2})",
                                {"shot": shot_id, "check": info2},
                            )
                            break
                        await log_fn(
                            "stage_subject",
                            f"[{shot_id}] Candidate {attempt} rejected: a person is still in frame ({info2})",
                            {"shot": shot_id, "check": info2},
                        )
                    if not accepted:
                        drawn_scene(img_path, width, height)
                        await log_fn(
                            "stage_subject",
                            f"[{shot_id}] Every candidate had a person; drew the shot instead",
                            {"shot": shot_id},
                        )

        # The look is carried by the video recipe, applied to every frame of the
        # finished visual track, so the frame itself is left alone: treating the
        # keyframe and then the reel would posterise the same picture twice.
        await log_fn(
            "stage_style",
            f"[{shot_id}] Look carried by the video recipe: {style.label}",
            {"shot": shot_id},
        )

        if not skip_generation or not raw_clip_path.exists():
            await log_fn(
                "stage_video",
                f"[{shot_id}] Generating motion shot ({base_dur:.1f}s)",
                {"shot": shot_id},
            )
            _, vid_prov = await router.execute_with_failover(
                "video",
                lambda ep, pr=sc["visual_prompt"], kp=str(img_path), op=str(raw_clip_path), d=base_dur, m=sc.get(
                    "motion", "push_in"
                ): generate_video_clip(ep, pr, kp, op, d, width, height, fps, m),
                log_fn,
            )
            sc["video_provider"] = vid_prov

        t_start = float(sc.get("trim_start", 0.0))
        t_end = float(sc.get("trim_end", base_dur))
        if t_end <= t_start:
            t_end = base_dur
        speed = max(0.25, min(4.0, float(sc.get("speed", 1.0))))
        clip_len = max(0.5, (t_end - t_start) / speed)
        sc["effective_duration"] = round(clip_len, 2)

        vf_filters = [
            f"trim=start={t_start:.3f}:end={t_end:.3f}",
            f"setpts=(PTS-STARTPTS)/{speed:.4f}",
            f"scale={width}:{height}:force_original_aspect_ratio=increase",
            f"crop={width}:{height}",
            f"fps={fps}",
            "format=yuv420p",
        ]
        await run_cmd(
            [
                "ffmpeg", "-y", "-i", str(raw_clip_path),
                "-vf", ",".join(vf_filters),
                "-an", "-c:v", "libx264", "-crf", "18", "-preset", "fast",
                "-threads", "2", "-x264-params", "threads=2", str(proc_clip_path),
            ]
        )
        rendered_clips.append(proc_clip_path)

        padded_voice = assets_dir / f"{shot_id}_voice_padded.wav"
        await run_cmd(
            [
                "ffmpeg", "-y", "-i", str(tts_path),
                "-af", f"apad=whole_dur={clip_len:.3f},atrim=0:{clip_len:.3f}",
                "-ar", "44100", "-ac", "2", str(padded_voice),
            ]
        )
        voice_segments.append(padded_voice)

    # Two shots that look alike do not read as a cut. A dissolve between near
    # identical pictures is invisible, and a hard cut between them reads as the
    # reel stumbling, because a viewer cannot tell that apart from a bad join.
    # Measure each pair before the stitch and say so: the fix belongs in which
    # clips were chosen, not in the transition that would paper over it.
    duplicate_pairs = []
    if len(rendered_clips) > 1:
        pair_tmp = project_dir / "pairdiff"
        pair_tmp.mkdir(exist_ok=True)
        for _i in range(1, len(rendered_clips)):
            _diff = await clip_pair_difference(rendered_clips[_i - 1], rendered_clips[_i], pair_tmp)
            _prev = scenes[_i - 1].get("id", "shot_%02d" % _i)
            _next = scenes[_i].get("id", "shot_%02d" % (_i + 1))
            _near = _diff < NEAR_DUPLICATE_DIFF
            await log_fn(
                "clip_near_duplicate" if _near else "clip_pair_difference",
                (
                    "%s -> %s are near duplicates (%.3f): a transition between them will not read as a cut" % (_prev, _next, _diff)
                    if _near
                    else "%s -> %s differ by %.3f" % (_prev, _next, _diff)
                ),
                {
                    "prev": _prev,
                    "next": _next,
                    "diff": round(_diff, 4),
                    "threshold": NEAR_DUPLICATE_DIFF,
                    "near_duplicate": _near,
                },
            )
            if _near:
                # The position travels with the names: a name can be reused or
                # edited by a person, a position is what the reel actually shows.
                duplicate_pairs.append(
                    {
                        "prev": _prev,
                        "next": _next,
                        "prev_index": _i,
                        "next_index": _i + 1,
                        "diff": round(_diff, 4),
                    }
                )
    timeline["duplicate_pairs"] = duplicate_pairs

    await log_fn("stage_assemble", "Stitching cuts & transitions", {})
    video_track = project_dir / "video_track.mp4"
    if len(rendered_clips) == 1:
        await run_cmd(["ffmpeg", "-y", "-i", str(rendered_clips[0]), "-c", "copy", str(video_track)])
    else:
        # Stitch pairwise. One filter graph holding every clip decodes all of
        # them at once and blows a 512MB instance; two inputs per pass keeps
        # the transitions and stays inside the budget.
        current_clip = rendered_clips[0]
        current_dur = float(scenes[0]["effective_duration"])
        for i in range(1, len(rendered_clips)):
            prev_dur = current_dur
            trans = scenes[i].get("transition", "fade")
            xfade_dur = 0.35 if trans != "none" and prev_dur > 1.0 else 0.0
            step_out = project_dir / f"stitch_{i}.mp4"
            if xfade_dur > 0:
                t_name = (
                    trans
                    if trans in {"fade", "wipeleft", "wiperight", "dissolve", "slideup"}
                    else "fade"
                )
                offset = max(0.1, prev_dur - xfade_dur)
                await run_cmd(
                    [
                        "ffmpeg", "-y", "-i", str(current_clip), "-i", str(rendered_clips[i]),
                        "-filter_complex",
                        f"[0:v][1:v]xfade=transition={t_name}:duration={xfade_dur:.3f}:offset={offset:.3f}[v]",
                        "-map", "[v]", "-c:v", "libx264", "-crf", "20", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", str(step_out),
                    ]
                )
                current_dur = prev_dur + float(scenes[i]["effective_duration"]) - xfade_dur
            else:
                await run_cmd(
                    [
                        "ffmpeg", "-y", "-i", str(current_clip), "-i", str(rendered_clips[i]),
                        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                        "-map", "[v]", "-c:v", "libx264", "-crf", "20", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", str(step_out),
                    ]
                )
                current_dur = prev_dur + float(scenes[i]["effective_duration"])
            current_clip = step_out
        await run_cmd(["ffmpeg", "-y", "-i", str(current_clip), "-c", "copy", str(video_track)])

    vid_info = await probe_media(str(video_track))
    total_dur = float(vid_info["format"]["duration"])

    await log_fn("stage_audio", "Mixing voice & music (-14 LUFS sidechain ducked)", {})
    voice_list = project_dir / "voice_concat.txt"
    voice_list.write_text("\n".join([f"file '{p.resolve()}'" for p in voice_segments]), encoding="utf-8")
    voice_full = project_dir / "voice_full.wav"
    await run_cmd(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(voice_list), "-c", "copy", str(voice_full)]
    )

    music_full = project_dir / "music_full.wav"
    if not skip_generation or not music_full.exists():
        await router.execute_with_failover(
            "music",
            lambda ep: generate_music_bed(
                ep, timeline.get("music_prompt", "cinematic score"), total_dur + 1.0, str(music_full)
            ),
            log_fn,
        )

    v_gain = float(timeline.get("voice_gain", 1.0))
    m_gain = float(timeline.get("music_gain", 0.22))
    mixed_audio = project_dir / "mixed_audio.wav"
    await run_cmd(
        [
            "ffmpeg", "-y", "-i", str(voice_full), "-i", str(music_full),
            "-filter_complex",
            f"[0:a]volume={v_gain:.2f}[vo];"
            f"[1:a]atrim=0:{total_dur:.3f},volume={m_gain:.2f}[bg];"
            f"[bg][vo]sidechaincompress=threshold=0.03:ratio=4:attack=20:release=250[ducked];"
            f"[vo][ducked]amix=inputs=2:duration=first:dropout_transition=2,loudnorm=I=-14:TP=-1.5:LRA=11[aout]",
            "-map", "[aout]", "-ar", "44100", "-ac", "2", str(mixed_audio),
        ]
    )

    cap_dir = project_dir / "captions"
    ass_path = project_dir / "captions.ass"
    burn_subs = timeline.get("burn_subtitles", True)
    boxes: list[dict] = []
    plates: list[dict] = []
    face_used = ""
    used_subtitle_engine = False
    if burn_subs:
        try:
            boxes, plates, face_used = write_caption_pngs(
                scenes, cap_dir, width, height, style, assets_dir, fps=fps
            )
            await log_fn(
                "stage_captions",
                f"Captions drawn with the style's own face ({len(boxes)} blocks)",
                {
                    "blocks": len(boxes),
                    "face": face_used,
                    "plates": len(plates),
                    "size": boxes[0].get("reel_size") if boxes else None,
                    "median_ink": boxes[0].get("median_ink") if boxes else None,
                    "target_ink": boxes[0].get("target_ink") if boxes else None,
                },
            )
        except _NoShaper:
            raise
        except Exception as exc:
            used_subtitle_engine = True
            boxes = write_ass(scenes, str(ass_path), width, height, style, assets_dir)
            await log_fn(
                "stage_captions",
                f"Caption plates could not be drawn, fell back to the subtitle engine ({exc})",
                {"blocks": len(boxes)},
            )
    print(
        "captions: drew with %s"
        % ("the subtitle-engine fallback" if used_subtitle_engine else "the style's own plates"),
        flush=True,
    )
    bed = caption_bed(boxes, width, height, assets_dir, project_dir / "caption_bed.png")
    if bed:
        await log_fn(
            "stage_captions",
            "Caption bed laid behind the band: the frame under the type was too bright to read against",
            {"blocks": len(boxes)},
        )
    pre_fps = project_dir / "master_base.mp4"

    # The style is a locked recipe applied to every frame of the visual track,
    # before the captions are burned, so the type is never treated or grained.
    try:
        from stylevideo import export_graph as style_graph

        styled_track = project_dir / "video_track_styled.mp4"
        await run_cmd(
            [
                "ffmpeg", "-y", "-i", str(video_track),
                "-filter_complex", style_graph(
                    style.id, seconds=float(total_dur), width=width, height=height
                ),
                "-map", "[v]", "-an",
                "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-threads", "2",
                str(styled_track),
            ]
        )
        video_track = styled_track
        await log_fn(
            "stage_style_video",
            f"Look applied to every frame of the reel: {style.label}",
            {"style": style.id},
        )
    except Exception as exc:
        await log_fn(
            "stage_style_video",
            f"Video look skipped, frames ship untreated ({exc})",
            {"style": style.id},
        )

    # Captions are pictures now: one transparent plate per block, overlaid in
    # reel time with its own fade and rise. Nothing hands Arabic to a subtitle
    # renderer that might not carry the glyph.
    cmd_mux = ["ffmpeg", "-y", "-i", str(video_track), "-i", str(mixed_audio)]
    graph_parts: list[str] = []
    next_input = 2
    current = "[0:v]"
    if bed:
        bed_top = int(bed["top"])
        cmd_mux.extend(["-i", str(bed["path"])])
        graph_parts.append(f"[0:v][{next_input}:v]overlay=0:{bed_top}[vbed]")
        current = "[vbed]"
        next_input += 1
    if used_subtitle_engine and ass_path.exists() and ass_path.stat().st_size > 0:
        escaped_ass = (
            str(ass_path.resolve()).replace("\\", "/").replace(":", "\\" + ":")
        )
        graph_parts.append(f"{current}subtitles=filename='{escaped_ass}'[vsub]")
        current = "[vsub]"
    # Contrast gate. Every block is graded against the pixels actually behind
    # it, inside its own box, with any scrim counted as background, because the
    # scrim is what the type fights. The worst block is reported every time; a
    # block under the floor gets a scrim built from its own background, and the
    # blocks that already read get nothing.
    # The definition the numbers in this gate are produced under, recorded with
    # them so a later re-measure lands on the same figure: ink is the core glyph
    # height (plate alpha above 200, shadow and padding excluded) and contrast
    # is core glyph ink against the core of the background, measured inside the
    # block pulled in by the scrim margin and feather. Never a padded line box.
    _CORE_INSET_X = 21
    _CORE_INSET_Y = 15
    # Where the reference's own scrim puts the frame between its glyphs: measured
    # 0.018 to 0.046 of the frame's luminance. It decides which rung the ladder
    # takes, not whether the reel passes; the floor does that.
    _REF_SCRIM_CEILING = 0.046
    _GATE_DEFINITION = (
        "ink: core glyph height, plate alpha > 200, shadow and padding excluded; "
        "contrast: core glyph ink vs the median luminance of the non-glyph pixels in the "
        "same core, core inset 21 px horizontally and 15 px vertically, scrim counted as background"
    )
    scrims: dict[float, dict] = {}
    gate_worst = None
    # A scrim that did not land is not a contrast problem, and reporting a ratio
    # for it is how two rounds of numbers got graded off the block. It gets its
    # own reason and it fails the reel.
    gate_geometry = None
    try:
        import numpy as _np  # noqa: F401

        for _bi, _box in enumerate(boxes):
            _mid = (float(_box["start"]) + float(_box["end"])) / 2.0
            _frm = project_dir / ("contrast_%02d.png" % _bi)
            await run_cmd(
                ["ffmpeg", "-y", "-v", "error", "-ss", "%.3f" % _mid, "-i", str(video_track),
                 "-frames:v", "1", str(_frm)]
            )
            _plate_png = None
            _plate_left = 0
            _plate_top = 0
            for _p in plates:
                # The plate that belongs to THIS block. A ladder pasted over this
                # match, in the commit that capped the scrim solve, left every
                # block graded against the first block's plate: the wrong mask at
                # the wrong position, which is why the numbers disagreed with the
                # frames.
                if abs(float(_p["start"]) - float(_box["start"])) < 0.001:
                    _plate_png = _p["png"]
                    _plate_left = int(_p["left"])
                    _plate_top = int(_p["top"])
                    break
            if not _plate_png or not _frm.exists():
                continue
            _before = _frame_contrast(str(_frm), _box, _plate_png, _CORE_INSET_X, _CORE_INSET_Y)
            _after = _before
            _alpha = 0.0
            if _before["ratio"] < 4.5:
                # A small, light ladder: the edge does the separating now, so the
                # scrim stays soft and never becomes the plate that was rejected.
                for _a in [0.30, 0.40, 0.50, 0.60, 0.70]:
                    _scrim = _scrim_plate(project_dir / ("scrim_%02d.png" % _bi), _box, width, height, _a)
                    _composite = project_dir / ("contrast_%02d_scrim.png" % _bi)
                    await run_cmd(
                        [
                            "ffmpeg", "-y", "-v", "error", "-i", str(_frm),
                            "-i", _scrim["png"], "-filter_complex",
                            "overlay=%d:%d" % (_scrim["left"], _scrim["top"]), str(_composite),
                        ]
                    )
                    _after = _frame_contrast(str(_composite), _box, _plate_png, _CORE_INSET_X, _CORE_INSET_Y)
                    _alpha = _a
                    # The threshold is a landed-scrim test, not a contrast test:
                    # a scrim at the lightest rung already takes the block to
                    # about 0.67 of its ring, so 0.55 fired on a scrim that had
                    # landed perfectly and cut the ladder at its first rung. A
                    # scrim that missed leaves the block at its ring, about 1.0.
                    if _after.get("ring") and _after["bg"] > 0.90 * _after["ring"]:
                        # The block is no darker than the frame around it, so the
                        # scrim is not over the type. One second, and it is the
                        # check that would have caught every wrong number so far.
                        gate_geometry = (
                            "ink box not over the scrim: %s at %.2fs, the block reads "
                            "%.3f and its ring reads %.3f"
                            % (_box.get("shot"), _mid, _after["bg"], _after["ring"])
                        )
                        break
                    # Stop at the first rung that clears the floor. The old
                    # 12:1 aim is gone: on a 0.9-luminance background no scrim
                    # that is still a scrim reaches it, so it was a target
                    # nothing could hit and it does not belong in the spec.
                    # The rung is chosen so the block lands where the reference
                    # puts its blocks. Stopping at the first rung that merely
                    # clears 4.5 takes 0.60 on a bright sky, which reads 4.6:1,
                    # against the reference's 10.4 to 14.8, and is visibly lighter
                    # than the look that was approved on the frames. The floor is
                    # still the pass/fail rule; this only picks the rung, and it
                    # never goes past the top rung that is still a scrim.
                    if (_after["ratio"] >= 4.5 and _after["bg"] <= _REF_SCRIM_CEILING) or _a >= 0.70:
                        break
                scrims[round(float(_box["start"]), 3)] = _scrim
            _row = {
                "shot": _box.get("shot"),
                "at": round(_mid, 2),
                "contrast": _before["ratio"],
                "scrim_alpha": round(_alpha, 2),
                "contrast_after": _after["ratio"],
                "size": _box.get("size"),
                # The box the gate sampled and where the plate was drawn. Two
                # rounds of numbers were graded off the block because these were
                # never written down together.
                "box": [int(_box.get("top", 0)), int(_box.get("left", 0)),
                        int(_box.get("right", 0)), int(_box.get("bottom", 0))],
                "plate_at": [_plate_left, _plate_top],
                # what the block actually reads once the rung is on it
                "scrim_bg": round(float(_after.get("bg", 0.0)), 3),
                # the block's own median and the six cells under the ink, so the
                # number the floor judged travels with the ones it did not
                "block_bg": round(float(_after.get("bg_block", 0.0)), 3),
                "cells": _after.get("cells"),
                "scrim_ring": _after.get("ring"),
            }
            if gate_worst is None or _row["contrast_after"] < gate_worst["contrast_after"]:
                gate_worst = _row
            await log_fn(
                "caption_contrast",
                "Caption %s at %.2fs reads %.2f:1 against its own background%s"
                % (_row["shot"], _row["at"], _row["contrast"],
                   (", %.2f:1 with a %.2f scrim" % (_row["contrast_after"], _row["scrim_alpha"]))
                   if _row["scrim_alpha"] else ""),
                _row,
            )
        if gate_worst:
            await log_fn(
                "caption_contrast_worst",
                "Worst caption block: %s at %.2fs, %.2f:1 after the treatment, floor 4.5:1"
                % (gate_worst["shot"], gate_worst["at"], gate_worst["contrast_after"]),
                gate_worst,
            )
        timeline["caption_gate"] = {
            "ran": True,
            "definition": _GATE_DEFINITION,
            "floor": 4.5,
            # aim dropped: 12:1 is unreachable on a 0.9-luminance background with any scrim that is not a plate, so the floor is the requirement
            "worst": gate_worst,
            "ok": bool(gate_worst and gate_worst["contrast_after"] >= 4.5 and not gate_geometry),
        }
        if gate_geometry:
            timeline["caption_gate"]["reason"] = "ink box not over the scrim"
            timeline["caption_gate"]["detail"] = gate_geometry
            await log_fn("caption_gate_blocked", "Caption gate: %s" % gate_geometry,
                         {"reason": "ink box not over the scrim"})
        timeline["caption_gate_ok"] = timeline["caption_gate"]["ok"]
    except Exception as exc:
        # The gate fails closed on the artifact, not on the render: the reel is
        # still burned, because burning it again costs a generation, but the
        # artifact says the gate did not run. An ungated reel is not a reel that
        # passed, and nothing downstream may treat it as one.
        timeline["caption_gate"] = {"ran": False, "error": "%s: %s" % (type(exc).__name__, exc)}
        timeline["caption_gate_ok"] = False
        await log_fn(
            "caption_gate_failed",
            "The caption contrast gate did not run (%s). This reel is ungated and must not "
            "be reported complete or published." % exc,
            {"ran": False},
        )

    for plate_index, plate in enumerate(plates):
        _skey = round(float(plate["start"]), 3)
        if _skey in scrims and not scrims[_skey].get("placed"):
            scrims[_skey]["placed"] = True
            _s = scrims[_skey]
            cmd_mux.extend(
                [
                    "-loop", "1", "-framerate", str(fps),
                    "-t", f"{total_dur + 0.5:.3f}",
                    "-i", str(_s["png"]),
                ]
            )
            _st = float(plate["start"])
            _en = float(plate["end"])
            _fo = float(plate.get("fade_out", plate.get("fade", 0.3)))
            graph_parts.append(
                f"[{next_input}:v]format=rgba,"
                f"fade=in:st={_st:.3f}:d=0.10:alpha=1,"
                f"fade=out:st={max(_st, _en - _fo):.3f}:d={_fo:.3f}:alpha=1[scr{plate_index}]"
            )
            graph_parts.append(
                f"{current}[scr{plate_index}]overlay=x={int(_s['left'])}:y={int(_s['top'])}"
                f":enable='between(t,{_st:.3f},{_en:.3f})':eof_action=pass[vs{plate_index}]"
            )
            current = f"[vs{plate_index}]"
            next_input += 1
        cmd_mux.extend(
            [
                "-loop", "1", "-framerate", str(fps),
                "-t", f"{total_dur + 0.5:.3f}",
                "-i", str(plate["png"]),
            ]
        )
        start_s = float(plate["start"])
        end_s = float(plate["end"])
        fade_in_s = float(plate.get("fade", 0.3))
        fade_out_s = float(plate.get("fade_out", fade_in_s))
        out_at = max(start_s, end_s - fade_out_s)
        graph_parts.append(
            f"[{next_input}:v]format=rgba,"
            f"fade=in:st={start_s:.3f}:d={fade_in_s:.3f}:alpha=1,"
            f"fade=out:st={out_at:.3f}:d={fade_out_s:.3f}:alpha=1[cap{plate_index}]"
        )
        rise = int(plate.get("rise", 0))
        top_y = int(plate["top"])
        if rise:
            yexpr = f"{top_y + rise}-{rise}*min(1,max(0,(t-{start_s:.3f})/0.30))"
        else:
            yexpr = str(top_y)
        graph_parts.append(
            f"{current}[cap{plate_index}]overlay=x={int(plate['left'])}:y='{yexpr}'"
            f":enable='between(t,{start_s:.3f},{end_s:.3f})':eof_action=pass[v{plate_index}]"
        )
        current = f"[v{plate_index}]"
        next_input += 1
    graph_parts.append(f"{current}format=yuv420p[v]")
    cmd_mux.extend(["-filter_complex", ";".join(graph_parts), "-map", "[v]", "-map", "1:a"])
    cmd_mux.extend(
        [
            "-c:v", "libx264", "-crf", "17", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-threads", "2", "-x264-params", "threads=2",
            "-c:a", "aac", "-b:a", "192k", "-shortest", str(pre_fps),
        ]
    )
    await run_cmd(cmd_mux)

    # The size pair. The plate solved to a number; this measures the finished
    # frame with the same mask and reports both. If the frame does not land on
    # 0.0260 of the height the translation is wrong, the reel is the wrong size,
    # and the artifact says so with both numbers attached instead of a warning
    # nobody reads.
    try:
        _probe = project_dir / "size_probe.png"
        _pair = []
        for _bi, _box in enumerate(boxes):
            _mid = (float(_box["start"]) + float(_box["end"])) / 2.0
            _pp = None
            for _p in plates:
                if abs(float(_p["start"]) - float(_box["start"])) < 0.001:
                    _pp = _p["png"]
                    break
            if not _pp:
                continue
            await run_cmd(
                ["ffmpeg", "-y", "-v", "error", "-ss", "%.3f" % _mid, "-i", str(pre_fps),
                 "-frames:v", "1", str(_probe)]
            )
            _ink = _frame_ink(str(_probe), _box, _pp)
            _pair.append({"shot": _box.get("shot"), "at": round(_mid, 2),
                          "plate_ink": _plate_mask_ink(_pp), "frame_ink": _ink,
                          "frame_ratio": round(_ink / float(height), 4)})
        if _pair:
            _med = sorted(x["frame_ratio"] for x in _pair)[len(_pair) // 2]
            timeline["caption_size_pair"] = {
                "target_ratio": 0.0260,
                "plate_ratio": round(float(caption_spec().get("ink_height_ratio", 0)), 4),
                "blocks": _pair,
                "frame_median_ratio": _med,
                "ok": abs(_med - 0.0260) <= 0.0026,
            }
            await log_fn(
                "caption_size_pair",
                "Caption size: plate solved to %.4f, finished frame measured %.4f (target 0.0260)"
                % (float(caption_spec().get("ink_height_ratio", 0)), _med),
                timeline["caption_size_pair"],
            )
            if not timeline["caption_size_pair"]["ok"]:
                timeline["caption_gate_ok"] = False
    except Exception as exc:
        timeline["caption_size_pair"] = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
        timeline["caption_gate_ok"] = False

    final_mp4 = project_dir / "final_output.mp4"
    await interpolate_fps_if_needed(str(pre_fps), str(final_mp4), fps)

    final_probe = await probe_media(str(final_mp4))
    await log_fn(
        "stage_verified",
        f"Master complete: {total_dur:.2f}s @ {width}x{height} {fps}fps",
        {"duration": total_dur, "resolution": f"{width}x{height}", "fps": fps},
    )

    timeline["scenes"] = scenes
    # An ungated reel is not a reel. The file stays on disk so the gate's
    # frames can be inspected, but nothing downstream is handed a playable
    # URL for a run that did not pass.
    if timeline.get("caption_gate_ok"):
        timeline["output_url"] = f"/workspace/{project_dir.name}/final_output.mp4"
    else:
        timeline["output_url"] = None
        timeline["output_withheld"] = "caption gate did not pass; the reel is not published"
    timeline["probe"] = final_probe["format"]
    timeline["streams"] = [
        {"codec_type": s.get("codec_type"), "codec_name": s.get("codec_name"),
         "width": s.get("width"), "height": s.get("height"), "r_frame_rate": s.get("r_frame_rate")}
        for s in final_probe.get("streams", [])
    ]
    (project_dir / "project.json").write_text(json.dumps(timeline, indent=2), encoding="utf-8")
    return timeline
