"""Every field a project carries has to survive the render.

A render rebuilds the timeline out of the pictures and writes that back, so a
field that is only set at creation exists until the first render and then is
gone. That is silent: the project looks correct in every check that stops at
creation, and the first place it is wrong is wherever something reads the
finished reel - the sweep that decides what is his work, for instance.

This test fails when somebody adds a field to the create request without adding
it to PROJECT_FIELDS, and when the carrier drops one. It needs no render.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from main import CreateJobRequest, PROJECT_FIELDS, _carry_project_fields


def test_every_request_field_is_carried():
    requested = set(CreateJobRequest.model_fields) - {"prompt"}
    missing = requested - set(PROJECT_FIELDS)
    assert not missing, (
        "these create-request fields are never carried onto the finished reel: "
        + ", ".join(sorted(missing))
        + " - add them to PROJECT_FIELDS in main.py"
    )


def test_carrier_keeps_every_field():
    # Every value here is deliberately not the field's default. Presence is not
    # survival: a field that comes back as its default passes a key check and is
    # wrong, which is how the proof flag would have failed had its default been
    # true. A proof reel with proof true and shots 2, where the defaults are
    # false and 3, is exactly the case this catches.
    config = {
        "duration": 7,
        "aspect": "4:5",
        "fps": 24,
        "style": "sawa",
        "look": "warm 35mm, soft grain",
        "look_image": "",
        "shots": 5,
        "proof": True,
    }
    rebuilt = {"title": "x", "scenes": [{"id": "shot_01"}]}
    out = _carry_project_fields(rebuilt, config)
    for field, value in config.items():
        if field == "look_image":
            continue
        assert out.get(field) == value, "%s did not survive the render" % field
    assert out["proof"] is True


def test_carrier_does_not_invent_fields():
    out = _carry_project_fields({"scenes": []}, {})
    assert out.get("proof") is False
    assert "shots" not in out
