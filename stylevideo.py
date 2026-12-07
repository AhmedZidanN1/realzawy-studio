"""A named style as a portable ffmpeg filter graph.

The look has to travel. A style that only exists inside this app is a feature of
this app, so every style here exports as one plain filter-graph string with all
of its numbers inline: no LUT file, no palette image, no sidecar. Any build with
ffmpeg can take the string and get the same look on any footage, frame by frame,
which is what makes it hold across motion instead of only on a still.

How the palette becomes a graph: the style's locked swatches are sorted by
luminance into a ramp, the frame's luminance is mapped through that ramp as a
duotone-style transfer, and the result is blended back over the original at a
fixed strength. That keeps the colours locked to the palette without washing a
night scene in one swatch, which is what a straight per-channel curve does.
Photographic styles skip the ramp and use light grading only.

Usage, in any build:
    ffmpeg -i in.mp4 -filter_complex "<graph>" -map "[v]" -map 0:a? out.mp4
"""

from __future__ import annotations

from styles import STYLES, get_style

# Styles that should keep their own colour and only be graded, and the strength
# of the palette ramp for the ones that take it.
_GRADE_ONLY = {"cinematic", "documentary", "pixar3d"}
_RAMP_STRENGTH = {
    "biscouta": 0.72,
    "papercut": 0.68,
    "anime": 0.60,
    "comic": 0.66,
    "watercolour": 0.55,
    "kinetic-type": 0.50,
}
_FINISH = {
    "cinematic": "eq=contrast=1.10:saturation=0.95,vignette=PI/5,noise=alls=3:allf=t+u",
    "documentary": "eq=saturation=0.98:contrast=1.02,noise=alls=2:allf=t",
    "pixar3d": "unsharp=5:5:0.8:5:5:0.0,eq=saturation=1.18:contrast=1.04",
    "anime": "unsharp=5:5:0.9:5:5:0.0,eq=saturation=1.22:contrast=1.05",
    "papercut": "unsharp=7:7:1.1:7:7:0.0,eq=saturation=1.10:contrast=1.06",
    "kinetic-type": "eq=saturation=1.05:contrast=1.10",
    "watercolour": "gblur=sigma=0.7,unsharp=5:5:0.6:5:5:0.0,eq=saturation=0.92:contrast=0.98",
    "comic": "eq=saturation=1.30:contrast=1.16,unsharp=5:5:1.0:5:5:0.0",
    "biscouta": "eq=saturation=0.90:contrast=1.12,noise=alls=5:allf=t+u",
}


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    v = value.strip().lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def _luma(rgb: tuple[int, int, int]) -> float:
    r, g, b = rgb
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ramp_curves(palette: tuple[str, ...]) -> str:
    """The palette as a luminance ramp, one curve per output channel."""
    swatches = sorted((_hex_to_rgb(c) for c in palette), key=_luma)
    if len(swatches) == 1:
        swatches = [(0, 0, 0), swatches[0], (255, 255, 255)]
    lumas = [_luma(s) for s in swatches]
    lo, hi = lumas[0], lumas[-1]
    span = (hi - lo) or 1.0
    xs = [0.0] + [max(0.002, min(0.998, (v - lo) / span)) for v in lumas[1:-1]] + [1.0]
    xs = sorted(xs)
    parts = []
    for ch, name in enumerate(("r", "g", "b")):
        ys = []
        for rgb in swatches:
            y = min(1.0, max(0.0, rgb[ch] / 255.0))
            # A palette can dip between swatches; the curve must still rise.
            ys.append(max(y, ys[-1]) if ys else y)
        pts = [f"{x:.3f}/{y:.3f}" for x, y in zip(xs, ys)]
        pts[0] = f"0/{ys[0]:.3f}"
        pts[-1] = f"1/{ys[-1]:.3f}"
        parts.append(f"{name}='{' '.join(pts)}'")
    return "curves=" + ":".join(parts)


# Styles that must read as drawn, not merely graded: posterise the luminance into
# flat bands and lay the outlines over it. (levels, ink opacity)
_DRAWN = {
    "anime": (28, 0.55),
    "comic": (34, 0.70),
    "papercut": (24, 0.40),
    "watercolour": (40, 0.28),
    "kinetic-type": (48, 0.22),
}


def _posterise(levels: int) -> str:
    """Flat bands on luminance only, so chroma survives the flattening."""
    step = max(1, 255 // max(2, levels // 4))
    return "format=yuv420p,lutyuv=y='round(val/" + str(step) + ")*" + str(step) + "',format=gbrp"


def grade_string(style_id: str) -> str:
    """The style's own grade, built from its numbers. Subtle by design: it makes
    different sources sit together without announcing itself."""
    from styles import grade_of

    g = grade_of(style_id)
    black, white = g["black"], g["white"]
    warm, cool = g["warm"], g["cool"]
    parts = [f"curves=all='0/{black:.3f} 0.5/0.5 1/{white:.3f}'"]
    if warm or cool:
        parts.append(
            "colorbalance="
            f"rs={-cool:.3f}:gs=0.0:bs={cool:.3f}:"
            f"rh={warm:.3f}:gh={warm / 5:.3f}:bh={-warm:.3f}"
        )
    parts.append(f"eq=saturation={g['sat']:.2f}:contrast={g['contrast']:.2f}")
    if g["grain"]:
        parts.append(f"noise=alls={int(g['grain'])}:allf=t+u")
    return ",".join(parts)


def camera_string(style_id: str, seconds: float = 8.0, width: int = 720, height: int = 1280) -> str:
    """How the shot moves inside the frame, per style. Applied to the visual
    track so the movement is the style's, not the source clip's."""
    from styles import motion_of

    m = motion_of(style_id)
    frames = max(2, int(round(seconds * 30)))
    move = m["camera"]
    if move == "push_in":
        z = "1+0.10*on/" + str(frames)
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif move == "drift_right":
        z = "1.06"
        x = "(iw-iw/zoom)*on/" + str(frames)
        y = "ih/2-(ih/zoom/2)"
    elif move == "parallax":
        z = "1+0.06*on/" + str(frames)
        x = "(iw-iw/zoom)*(0.5+0.25*sin(on/" + str(frames) + "*3.1416))"
        y = "ih/2-(ih/zoom/2)"
    else:
        return ""
    return f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={int(width)}x{int(height)}:fps=30"


def export_graph(style_id: str, drawn: bool = False, seconds: float = 0.0,
                 width: int = 0, height: int = 0) -> str:
    """The look as one filter-graph string, portable to any ffmpeg build.

    A style is its own grade plus its own camera move. `drawn=True` adds the
    palette-ramp and outline treatment, which is an option for illustration
    sources, not the studio's default identity."""
    style = get_style(style_id) or get_style("cinematic")
    grade = grade_string(style.id)
    camera = camera_string(style.id, seconds, width or 720, height or 1280) if seconds else ""
    chain = f"{camera},{grade}" if camera else grade
    if not drawn:
        return f"[0:v]{chain},format=yuv420p[v]"
    strength = _RAMP_STRENGTH.get(style.id, 0.6)
    curves = ramp_curves(tuple(style.palette))
    levels, ink = _DRAWN.get(style.id, (32, 0.45))
    ramp = f"format=gbrp,{curves},{_posterise(levels)}"
    return (
        f"[0:v]format=gbrp,split=3[base][g][e];"
        f"[g]{ramp}[ramp];"
        f"[e]format=gray,edgedetect=low=0.08:high=0.28,negate,format=gbrp[lines];"
        f"[base][ramp]blend=all_mode=normal:all_opacity={strength:.2f}[flat];"
        f"[flat][lines]blend=all_mode=multiply:all_opacity={ink:.2f},"
        f"{chain},format=yuv420p[v]"
    )


def export_bundle() -> dict:
    """Every named style as its own portable string, grade only."""
    return {s.id: export_graph(s.id) for s in STYLES}


def render(src: str, dst: str, style_id: str, drawn: bool = False, seconds: float = 0.0) -> str:
    """Apply a style to a clip, frame by frame."""
    import subprocess

    import json

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "json", src],
        capture_output=True, text=True, check=True,
    )
    st = (json.loads(probe.stdout).get("streams") or [{}])[0]
    graph = export_graph(
        style_id, drawn=drawn, seconds=seconds,
        width=int(st.get("width") or 720), height=int(st.get("height") or 1280),
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", src,
            "-filter_complex", graph,
            "-map", "[v]", "-map", "0:a?",
            "-c:a", "copy",
            dst,
        ],
        check=True,
    )
    return dst
