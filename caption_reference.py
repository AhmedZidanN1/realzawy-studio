#!/usr/bin/env python3
"""The size the studio solves for a face at a target ink height.

Manus draws its own captions in JS, so the only thing that binds the two builds
is a number both can produce and check: given a face and a target, what size does
the band come out at, and what ink did it actually measure. This script runs the
render's own solve, not a copy of it, so the number it prints is the number a
reel would use.

    python3 caption_reference.py --style cinematic --height 1920
    python3 caption_reference.py --style cinematic --target 54.5 --text "line one|line two"

The face comes from the style, because a style is what carries a face. --target
is converted back into a frame height, since the studio's target is a ratio of
the frame and not a free number: target = height * ink_height_ratio.
"""

import argparse
import json
import pathlib
import tempfile

from pipeline import write_caption_pngs
from styles import caption_spec, get_style


def main() -> None:
    spec = caption_spec()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--style", required=True, help="style id, e.g. cinematic")
    parser.add_argument("--width", type=int, default=1080)
    parser.add_argument("--height", type=int, default=1920)
    parser.add_argument(
        "--target",
        type=float,
        default=None,
        help="ink height in pixels; the frame height is derived from the spec ratio",
    )
    parser.add_argument(
        "--text",
        default="",
        help="caption lines separated by | (default: one line that reads from a distance)",
    )
    args = parser.parse_args()

    height = args.height
    if args.target:
        height = int(round(args.target / spec["ink_height_ratio"]))
    target_ink = max(8, int(round(height * spec["ink_height_ratio"])))

    texts = [t.strip() for t in args.text.split("|") if t.strip()]
    if not texts:
        texts = ["\u0633\u0637\u0631 \u0648\u0627\u062d\u062f \u0628\u064a\u062a\u0642\u0631\u0627 \u0645\u0646 \u0645\u0633\u0627\u0641\u0629"]
    scenes = [
        {"id": "shot_%02d" % (i + 1), "subtitle": t, "duration": 1.0}
        for i, t in enumerate(texts)
    ]

    out = pathlib.Path(tempfile.mkdtemp(prefix="caption-reference-"))
    style = get_style(args.style)
    boxes, plates, face = write_caption_pngs(
        scenes, out, args.width, height, style, out, fps=30
    )
    if not boxes:
        raise SystemExit("no caption block was drawn")

    print(
        json.dumps(
            {
                "spec_version": json.loads(
                    (pathlib.Path(__file__).resolve().parent / "caption_spec.json").read_text(
                        encoding="utf-8"
                    )
                )["spec_version"],
                "style": args.style,
                "face": face,
                "width": args.width,
                "height": height,
                "target_ink": target_ink,
                "ink_height_ratio": spec["ink_height_ratio"],
                "size": boxes[0].get("reel_size"),
                "median_ink": boxes[0].get("median_ink"),
                "blocks": [
                    {
                        "text": t,
                        "size": b.get("size"),
                        "ink_h": b["bottom"] - b["top"],
                        "ink_bottom_ratio": round(b["bottom"] / float(height), 4),
                    }
                    for t, b in zip(texts, boxes)
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
