import numpy as np
import pytest

from video_frame_extractor import recent


@pytest.fixture(autouse=True)
def dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("VFE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("VFE_CACHE_DIR", str(tmp_path / "cache"))


def _clip(tmp_path, name):
    p = tmp_path / name
    p.write_bytes(b"x")
    return p


def test_newest_first_capped_and_deduped(tmp_path):
    clips = [_clip(tmp_path, f"c{i}.mp4") for i in range(7)]
    for c in clips:
        recent.touch("clips", c)
    recent.touch("clips", clips[2])
    names = [e.name for e in recent.entries("clips")]
    assert names == ["c2.mp4", "c6.mp4", "c5.mp4", "c4.mp4", "c3.mp4"]
    assert recent.entries("projects") == []


def test_position_and_thumb_kept_on_plain_touch(tmp_path):
    c = _clip(tmp_path, "a.mp4")
    thumb = recent.write_thumb(c, np.zeros((1080, 1920, 3), np.uint8))
    recent.touch("clips", c, position=42, thumb=thumb)
    recent.touch("clips", c)
    e = recent.last("clips")
    assert (e.position, e.thumb) == (42, thumb)
    import cv2
    assert cv2.imread(thumb).shape[:2] == (180, recent.THUMB_W)


def test_missing_files_dropped_and_clear(tmp_path):
    a, b = _clip(tmp_path, "a.mp4"), _clip(tmp_path, "b.mp4")
    recent.touch("clips", a)
    recent.touch("clips", b)
    b.unlink()
    assert recent.last("clips").name == "a.mp4"
    recent.clear("clips")
    assert recent.last("clips") is None
