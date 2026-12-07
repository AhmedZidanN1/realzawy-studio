"""Named looks for the studio.

Every style is a locked recipe: the prompt pattern the image model sees, the
negatives that keep the frame clean, the motion and transition defaults, and
the caption treatment that belongs with the look. One style is chosen per
project and applied to every scene, so a reel cannot drift between shots.
"""

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Caption:
    font_arabic: str
    font_latin: str
    size_ratio: float      # of frame height
    colour: str            # ASS &HAABBGGRR
    outline_colour: str
    outline_ratio: float   # of frame height
    shadow_ratio: float
    y_ratio: float         # caption baseline from the top
    fade_ms: int
    rise_ratio: float
    tracking: float
    bold: bool = True
    max_lines: int = 3
    scrim: bool = False    # a translucent box, only where legibility needs it
    second_band_ratio: float = 0.0   # 0 = one band; >0 = a second title band, measured from the top
    second_colour: str = ""
    top_limit_ratio: float = 0.52    # captions may not climb above this


# The caption band, measured once from the reference frame (1080x1920) rather
# than chosen per style: the glyph bottom sits at 0.805 of the frame height, the
# type's ink is 0.0229 of the height (44px at 1920, measured on his own reel), one line whole, no
# stroke, and a black shadow at 50% sits behind the type with a 12px blur and
# a +3px offset. Fades are 9 frames in and 8 out. The pixel values scale with the
# frame height, so 1080x1920 and any other size land on the same band.
# The band is one file, not a constant in this module: caption_spec.json sits
# next to this file and both builds read it, so the Python studio and the Node
# studio cannot hold two copies of the same numbers. The header in that file
# carries spec_version and the sha256 of this file, so a stale pairing is
# visible rather than silent.
CAPTION_SPEC_PATH = Path(__file__).resolve().parent / "caption_spec.json"
_CAPTION_KEYS = (
    "ink_height_ratio",
    "ink_bottom_ratio",
    "shadow_blur_px",
    "shadow_offset_px",
    "shadow_alpha",
    "fade_in_frames",
    "fade_out_frames",
    "lines",
)


def _load_caption_spec() -> dict:
    raw = json.loads(CAPTION_SPEC_PATH.read_text(encoding="utf-8"))
    version = raw.get("spec_version")
    if version != 1:
        raise RuntimeError(
            f"caption_spec.json is spec_version {version!r}, this reader speaks 1"
        )
    return {key: raw[key] for key in _CAPTION_KEYS}


CAPTION_SPEC = _load_caption_spec()


def caption_spec() -> dict:
    """A copy, so a caller can scale the numbers without editing the studio."""
    return dict(CAPTION_SPEC)


@dataclass(frozen=True)
class Style:
    id: str
    label: str
    prompt_pattern: str
    negative: str
    motions: tuple
    transitions: tuple
    caption: Caption
    never: str
    palette: tuple


CINEMATIC = Caption(
    font_arabic="Noto Sans Arabic",
    font_latin="Noto Sans",
    size_ratio=0.050,
    colour="&H00FFFFFF",
    outline_colour="&H5A000000",
    outline_ratio=0.0021,
    shadow_ratio=0.0026,
    y_ratio=0.825,
    fade_ms=380,
    rise_ratio=0.014,
    tracking=0.6,
)

STYLES: tuple[Style, ...] = (
    Style(
        id="cinematic",
        label="سينمائي",
        prompt_pattern="{subject}, cinematic film still, 35mm anamorphic lens, shallow depth of field, "
        "natural directional light, fine film grain, rich contrast, colour graded",
        negative="no text, no lettering, no watermark, no logo, no caption, no border, no collage",
        motions=("push_in", "pan_right", "pull_out"),
        transitions=("none", "fade", "dissolve"),
        caption=CINEMATIC,
        never="no flat illustration, no cartoon shading, no oversaturation",
        palette=("#1B1F24", "#E8DCC8", "#B5713A"),
    ),
    Style(
        id="pixar3d",
        label="ثري دي بيكسار",
        prompt_pattern="{subject}, 3D animated feature film still, Pixar-style character rendering, "
        "soft global illumination, subsurface skin, rounded shapes, warm key light, "
        "high detail, octane render",
        negative="no text, no lettering, no watermark, no logo, no photo, no grainy film, no flat 2D",
        motions=("push_in", "pull_out", "pan_right"),
        transitions=("none", "fade", "slideup"),
        caption=Caption(
            font_arabic="Noto Sans Arabic",
            font_latin="Noto Sans",
            size_ratio=0.052,
            colour="&H00FFF6E6",
            outline_colour="&H6E2A1C10",
            outline_ratio=0.0026,
            shadow_ratio=0.0032,
            y_ratio=0.83,
            fade_ms=300,
            rise_ratio=0.02,
            tracking=0.2,
        ),
        never="no photoreal human skin, no horror, no dark grime",
        palette=("#F2B34B", "#3B6EA5", "#F6E7C9"),
    ),
    Style(
        id="anime",
        label="أنمي",
        prompt_pattern="{subject}, anime key visual, cel shaded, clean line art, vivid sky, "
        "dramatic rim light, detailed painted background, studio anime film still",
        negative="no text, no lettering, no watermark, no logo, no photoreal, no 3D render",
        motions=("push_in", "pan_right", "pull_out"),
        transitions=("none", "dissolve", "wipeleft"),
        caption=Caption(
            font_arabic="Noto Sans Arabic",
            font_latin="Noto Sans",
            size_ratio=0.052,
            colour="&H00FFFFFF",
            outline_colour="&H8C1A1230",
            outline_ratio=0.0032,
            shadow_ratio=0.0024,
            y_ratio=0.815,
            fade_ms=260,
            rise_ratio=0.02,
            tracking=0.0,
        ),
        never="no western cartoon proportions, no muddy colours",
        palette=("#F5D06F", "#2E6FA8", "#E86A5B"),
    ),
    Style(
        id="papercut",
        label="قص ورق",
        prompt_pattern="{subject}, layered paper cut-out art, construction paper texture, "
        "hand-cut edges with soft drop shadows, warm matte palette, depth between paper layers",
        negative="no text, no lettering, no watermark, no logo, no photoreal, no gloss",
        motions=("push_in", "pan_right", "pull_out"),
        transitions=("none", "slideup", "fade"),
        caption=Caption(
            font_arabic="Noto Naskh Arabic",
            font_latin="DejaVu Sans",
            size_ratio=0.048,
            colour="&H00F6EFE3",
            outline_colour="&H50221A12",
            outline_ratio=0.0018,
            shadow_ratio=0.0036,
            y_ratio=0.83,
            fade_ms=420,
            rise_ratio=0.012,
            tracking=0.8,
        ),
        never="no plastic shine, no neon, no photographic texture",
        palette=("#E4D3B4", "#8C5A3C", "#3E5C50"),
    ),
    Style(
        id="kinetic-type",
        label="تايبوجرافي متحرك",
        prompt_pattern="{subject}, graphic typographic composition, bold geometric shapes, "
        "poster art, strong diagonal layout, high contrast colour blocking, minimal detail",
        negative="no photo, no photoreal, no watermark, no logo, no busy texture, no lettering",
        motions=("push_in", "pull_out", "pan_right"),
        transitions=("none", "wipeleft", "slideup"),
        caption=Caption(
            font_arabic="Noto Sans Arabic",
            font_latin="Noto Sans",
            size_ratio=0.070,
            colour="&H00FFFFFF",
            outline_colour="&H64000000",
            outline_ratio=0.0030,
            shadow_ratio=0.0,
            y_ratio=0.790,
            fade_ms=220,
            rise_ratio=0.0,
            tracking=1.8,
            max_lines=2,
        ),
        never="no photographic background, no clutter behind the type",
        palette=("#0E0E12", "#F5F5F0", "#E23B3B"),
    ),
    Style(
        id="documentary",
        label="وثائقي",
        prompt_pattern="{subject}, documentary photograph, available light, 24mm lens, "
        "honest colour, slight motion blur, reportage framing, real texture",
        negative="no text, no lettering, no watermark, no logo, no stylisation, no heavy grade",
        motions=("pan_right", "push_in", "pull_out"),
        transitions=("none", "fade", "dissolve"),
        caption=Caption(
            font_arabic="Noto Naskh Arabic",
            font_latin="DejaVu Sans",
            size_ratio=0.040,
            colour="&H00F2F2F2",
            outline_colour="&H6E000000",
            outline_ratio=0.0016,
            shadow_ratio=0.0020,
            y_ratio=0.86,
            fade_ms=300,
            rise_ratio=0.008,
            tracking=0.4,
        ),
        never="no artificial lighting looks, no fantasy elements",
        palette=("#2B2B2B", "#C9C4BA", "#6E7A76"),
    ),
    Style(
        id="watercolour",
        label="ألوان مائية",
        prompt_pattern="{subject}, loose watercolour painting, wet washes bleeding into paper, "
        "soft pigment edges, visible paper grain, muted palette, hand painted",
        negative="no text, no lettering, no watermark, no logo, no photo, no sharp digital edges",
        motions=("push_in", "pull_out", "pan_right"),
        transitions=("none", "dissolve", "fade"),
        caption=Caption(
            font_arabic="Noto Naskh Arabic",
            font_latin="DejaVu Sans",
            size_ratio=0.046,
            colour="&H00FBF7EF",
            outline_colour="&H40201A14",
            outline_ratio=0.0014,
            shadow_ratio=0.0030,
            y_ratio=0.835,
            fade_ms=520,
            rise_ratio=0.010,
            tracking=0.6,
        ),
        never="no hard vector edges, no neon, no glossy render",
        palette=("#DCE6E3", "#7E9E9A", "#C97B63"),
    ),
    Style(
        id="comic",
        label="كوميك",
        prompt_pattern="{subject}, comic book panel art, bold ink outlines, halftone shading, "
        "flat primary colours, dramatic perspective, graphic shadows",
        negative="no text, no lettering, no speech bubbles, no watermark, no logo, no photo",
        motions=("push_in", "pan_right", "pull_out"),
        transitions=("none", "wipeleft", "slideup"),
        caption=Caption(
            font_arabic="Noto Sans Arabic",
            font_latin="Noto Sans",
            size_ratio=0.054,
            colour="&H00FFFFFF",
            outline_colour="&H90000000",
            outline_ratio=0.0036,
            shadow_ratio=0.0028,
            y_ratio=0.82,
            fade_ms=200,
            rise_ratio=0.024,
            tracking=0.2,
        ),
        never="no soft gradients, no airbrush realism",
        palette=("#F2D33C", "#D63A2F", "#1E4FA3"),
    ),
    Style(
        id="biscouta",
        label="ستايل بسكوتة",
        # Measured off the source page itself, not described from memory:
        # https://www.facebook.com/share/r/1EKuF9pTXM/ (28.03s, 1080x1920,
        # 30fps, 841 frames, sampled at 2fps, medians of five spread frames).
        # Geometry as fractions of frame height: header rule band 7.3-9.4%,
        # title line one top 11.9% with 3.1% cap height at 40% width, title
        # line two 15.8-17.5%, floor band from 75.6%, figure head to feet
        # 46.5-70.4% standing on the floor, handle 86.4-89.9%.
        prompt_pattern="{subject}, flat 2D vector illustration, near-black warm brown background, "
        "one white stick figure with a round head and stick limbs and a small red heart on its chest, "
        "one symbolic object with a warm radial glow behind it, flat ochre floor band across the "
        "bottom quarter, thin gold accents, flat fills, no gradients except the radial glow, "
        "no texture, no faces, no fingers, generous empty space in the upper half",
        negative="no text, no lettering, no watermark, no logo, no photographs, no 3D, no faces, "
        "no fingers, no gradients except the radial glow, no texture, no modern objects",
        motions=("push_in", "pull_out", "pan_right"),
        transitions=("none", "fade", "dissolve"),
        caption=Caption(
            font_arabic="Noto Naskh Arabic",
            font_latin="DejaVu Sans",
            size_ratio=0.044,
            colour="&H00F7F2EF",
            outline_colour="&H6E0D141D",
            outline_ratio=0.0022,
            shadow_ratio=0.0032,
            y_ratio=0.119,
            fade_ms=600,
            rise_ratio=0.006,
            tracking=1.0,
            max_lines=2,
            second_band_ratio=0.158,
            second_colour="&H0072A2BE",
            top_limit_ratio=0.08,
        ),
        never="no comedy styling, no casual modern look, no faces, no fingers",
        palette=("#1D140D", "#7D5B3B", "#BEA272", "#B34933", "#EFF2F7"),
    ),
)

BY_ID = {s.id: s for s in STYLES}


def get_style(style_id: str | None) -> Style:
    return BY_ID.get((style_id or "").strip(), BY_ID["cinematic"])


def list_styles() -> list[dict]:
    return [
        {
            "id": s.id,
            "label": s.label,
            "palette": list(s.palette),
            "never": s.never,
        }
        for s in STYLES
    ]


def build_visual_prompt(style: Style, subject_en: str, framing: str) -> str:
    """English subject first, then the style's own language, then the negatives."""
    base = style.prompt_pattern.format(subject=subject_en.strip().rstrip(","))
    return f"{base}, {framing}, {style.negative}"


# --- imitation mode -------------------------------------------------------
#
# A described look, or the palette of a reference frame, becomes a one-off
# recipe anchored to the nearest named style. The anchor keeps the physics of
# a known look (lighting language, negatives) while the description steers it.

_LOOK_WORDS = {
    "anime": ("أنمي", "انمي", "anime", "مانجا", "manga"),
    "comic": ("كوميك", "comic", "قصص مصورة", "halftone"),
    "papercut": ("ورق", "قص ورق", "paper", "papercut", "collage"),
    "watercolour": ("مائي", "ألوان مائية", "watercolor", "watercolour", "aquarelle"),
    "pixar3d": ("بيكسار", "ثري دي", "3d", "pixar", "cartoon 3d"),
    "kinetic-type": ("تايبو", "خطوط", "typography", "poster", "بوستر", "ملصق"),
    "documentary": ("وثائقي", "documentary", "reportage", "حقيقي"),
    "biscouta": ("بسكوتة", "ديني", "مديح", "devotional", "islamic"),
    "cinematic": ("سينمائي", "cinematic", "film", "فيلم", "واقعي"),
}


def match_style(description: str) -> Style:
    text = (description or "").lower()
    for style_id, words in _LOOK_WORDS.items():
        if any(w.lower() in text for w in words):
            return BY_ID[style_id]
    return BY_ID["cinematic"]


def derive_style(description: str, palette: tuple[str, ...] | None = None) -> Style:
    """Imitation mode: a reference look described in words, or a palette pulled
    from a reference frame, turned into a locked recipe for this project."""
    description = (description or "").strip()
    base = match_style(description)
    extra = description.replace(",", " ").strip()
    pattern = base.prompt_pattern
    if extra:
        pattern = pattern + ", " + extra
    return Style(
        id="custom",
        label="ستايل مخصص",
        prompt_pattern=pattern,
        negative=base.negative,
        motions=base.motions,
        transitions=base.transitions,
        caption=base.caption,
        never=base.never,
        palette=palette or base.palette,
    )


def palette_from_image(path: str) -> tuple[str, ...]:
    """Dominant colours of a reference frame, for a derived recipe."""
    from PIL import Image

    img = Image.open(path).convert("RGB")
    img.thumbnail((120, 120))
    quant = img.quantize(colors=5)
    pal = quant.getpalette() or []
    counts = sorted(quant.getcolors() or [], reverse=True)[:3]
    out = []
    for _, idx in counts:
        r, g, b = pal[idx * 3: idx * 3 + 3]
        out.append(f"#{r:02X}{g:02X}{b:02X}")
    return tuple(out) or ("#1B1F24", "#E8DCC8", "#B5713A")

# --- Grade and motion, per named style -------------------------------------
# A style is its own grade and its own motion signature, not a shared filter.
# grade: black and white points, warm highlights, cool shadows, saturation,
# contrast, grain. motion: how the type enters, how the shot moves inside the
# frame, and what the cut does between shots.
GRADES: dict = {
    "cinematic": dict(black=0.02, white=0.98, warm=0.05, cool=0.05, sat=0.92, contrast=1.05, grain=3),
    "pixar3d": dict(black=0.03, white=0.99, warm=0.03, cool=0.02, sat=1.10, contrast=1.03, grain=2),
    "anime": dict(black=0.02, white=1.00, warm=0.02, cool=0.04, sat=1.14, contrast=1.06, grain=0),
    "papercut": dict(black=0.03, white=0.97, warm=0.06, cool=0.03, sat=1.05, contrast=1.04, grain=2),
    "kinetic-type": dict(black=0.00, white=1.00, warm=0.00, cool=0.00, sat=1.00, contrast=1.10, grain=0),
    "documentary": dict(black=0.03, white=0.97, warm=0.01, cool=0.01, sat=0.98, contrast=1.02, grain=3),
    "watercolour": dict(black=0.05, white=0.96, warm=0.04, cool=0.02, sat=0.90, contrast=0.98, grain=2),
    "comic": dict(black=0.01, white=1.00, warm=0.02, cool=0.02, sat=1.20, contrast=1.12, grain=0),
    "biscouta": dict(black=0.04, white=0.95, warm=0.07, cool=0.04, sat=0.88, contrast=1.08, grain=4),
}

MOTION: dict = {
    "cinematic": dict(entrance="rise", camera="push_in", cut="dissolve", pace=1.0),
    "pixar3d": dict(entrance="pop", camera="push_in", cut="fade", pace=1.15),
    "anime": dict(entrance="wipe", camera="drift_right", cut="cut", pace=1.3),
    "papercut": dict(entrance="pop", camera="parallax", cut="slideup", pace=1.1),
    "kinetic-type": dict(entrance="wipe", camera="none", cut="cut", pace=1.6),
    "documentary": dict(entrance="rise", camera="drift_right", cut="fade", pace=0.85),
    "watercolour": dict(entrance="fade", camera="parallax", cut="dissolve", pace=0.75),
    "comic": dict(entrance="pop", camera="push_in", cut="cut", pace=1.45),
    "biscouta": dict(entrance="rise", camera="parallax", cut="dip", pace=0.95),
}


def grade_of(style_id: str) -> dict:
    return dict(GRADES.get(style_id, GRADES["cinematic"]))


def motion_of(style_id: str) -> dict:
    return dict(MOTION.get(style_id, MOTION["cinematic"]))

# A style's display face and weight, so two styles never read as one channel
# with two filters. Families here ship with the image (see Dockerfile).
FACES: dict = {
    "cinematic": dict(family="Noto Naskh Arabic", bold=False),
    "pixar3d": dict(family="Almarai", bold=True),
    "anime": dict(family="Cairo", bold=True),
    "papercut": dict(family="Reem Kufi", bold=True),
    "kinetic-type": dict(family="Tajawal", bold=True),
    "documentary": dict(family="Changa", bold=False),
    "watercolour": dict(family="El Messiri", bold=False),
    "comic": dict(family="Lemonada", bold=True),
    "biscouta": dict(family="Amiri", bold=True),
}


def face_of(style_id: str) -> dict:
    return dict(FACES.get(style_id, FACES["cinematic"]))
