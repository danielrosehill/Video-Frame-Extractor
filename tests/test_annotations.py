import json
import shutil
import subprocess

import numpy as np
import pytest

from video_frame_extractor import annotations as annotate
from video_frame_extractor import core


def blank(w=200, h=120):
    return np.full((h, w, 3), 128, np.uint8)


def test_each_kind_draws_and_leaves_input_untouched():
    img = blank()
    for kind in annotate.KINDS:
        a = {"kind": kind, "x1": 20, "y1": 20, "x2": 120, "y2": 90, "color": "#ff0000", "width": 4,
             "text": "Hi", "size": 24, "background": True}
        out = annotate.render(img, [a])
        assert out.shape == img.shape
        if kind != "blur":  # blur of a flat image is a no-op
            assert not np.array_equal(out, img), kind
    assert (img == 128).all()


def test_box_fills_with_colour_bgr():
    out = annotate.render(blank(), [{"kind": "box", "x1": 10, "y1": 10, "x2": 50, "y2": 50, "color": "#ff0000"}])
    assert tuple(out[30, 30]) == (0, 0, 255)


def test_blur_hides_detail():
    img = np.zeros((100, 100, 3), np.uint8)
    img[::2, :] = 255  # stripes
    out = annotate.render(img, [{"kind": "blur", "x1": 0, "y1": 0, "x2": 100, "y2": 100}])
    assert out[10:90, 10:90].std() < img.std() / 4


def test_text_bounds_grow_with_size():
    a = {"kind": "text", "x1": 0, "y1": 0, "x2": 10, "y2": 10, "text": "Label"}
    small = annotate.text_rect({**a, "size": 20})
    big = annotate.text_rect({**a, "size": 40})
    assert big[2] > small[2] and big[3] > small[3]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg needed")
def test_save_single_burns_in_and_records(tmp_path):
    clip = tmp_path / "c.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=gray:s=64x48:r=10:d=1",
                    "-c:v", "libx264", "-qp", "0", str(clip)], check=True)
    src = core.VideoSource(clip)
    ann = [{"kind": "box", "x1": 0, "y1": 0, "x2": 20, "y2": 20, "color": "#00ff00"}]
    clean = core.save_single(src, 3, tmp_path / "out")
    marked = core.save_single(src, 3, tmp_path / "out", annotations=ann)
    assert clean != marked and marked.stem.endswith("_annotated")
    m = json.loads((tmp_path / "out" / "manifest.json").read_text())
    entries = {f["file"]: f for f in m["frames"]}
    assert entries[marked.name]["annotations"] == ann and "annotations" not in entries[clean.name]
    assert set(src.hashes()) == {"md5", "sha1", "sha256"}
