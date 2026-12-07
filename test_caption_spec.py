#!/usr/bin/env python3
"""caption_spec.json names the file that reads it and what that file hashed to.

A header nobody checks is a comment. This checks it: if styles.py changes and the
header is not updated, the build goes red, which is the only way the pairing
cannot drift silently. It also proves the reader actually loads the file.

    python3 test_caption_spec.py      (or pytest)
"""

import hashlib
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent

SPEC_KEYS = (
    "ink_height_ratio",
    "ink_bottom_ratio",
    "shadow_blur_px",
    "shadow_offset_px",
    "shadow_alpha",
    "fade_in_frames",
    "fade_out_frames",
    "lines",
)


def _spec() -> dict:
    return json.loads((ROOT / "caption_spec.json").read_text(encoding="utf-8"))


def test_reader_hash_matches_header() -> None:
    spec = _spec()
    reader = ROOT / spec["read_by"]
    assert reader.is_file(), "%s is not next to caption_spec.json" % spec["read_by"]
    digest = hashlib.sha256(reader.read_bytes()).hexdigest()
    assert digest == spec["read_by_sha256"], (
        "caption_spec.json says %s hashed to %s, the committed file hashes to %s: "
        "update read_by_sha256 in the same commit that changes the reader"
        % (spec["read_by"], spec["read_by_sha256"], digest)
    )


def test_spec_version_is_what_the_reader_speaks() -> None:
    assert _spec()["spec_version"] == 1


def test_reader_loads_the_file_not_a_copy() -> None:
    import styles

    spec = _spec()
    loaded = styles.caption_spec()
    for key in SPEC_KEYS:
        assert loaded[key] == spec[key], "%s differs between the file and the reader" % key


def _run() -> int:
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok   %s" % name)
            except AssertionError as exc:
                failures += 1
                print("FAIL %s: %s" % (name, exc))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_run())
