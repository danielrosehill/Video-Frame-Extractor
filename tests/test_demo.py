import cv2
import pytest

from video_frame_extractor import demo


@pytest.mark.parametrize("kind,size", [("landscape", (1920, 1080)), ("portrait", (1080, 1920))])
def test_demo_clip_found_and_decodes(kind, size):
    path = demo.find(kind)
    assert path is not None, f"demo clip {kind} not found in {demo.candidate_dirs()}"
    cap = cv2.VideoCapture(str(path))
    try:
        assert (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))) == size
        assert int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) == 375
        ok, _ = cap.read()
        assert ok
    finally:
        cap.release()


def test_env_override(tmp_path, monkeypatch):
    (tmp_path / demo.CLIPS["portrait"]).write_bytes(b"x")
    monkeypatch.setenv("VFE_DEMO_DIR", str(tmp_path))
    assert demo.find("portrait") == tmp_path / demo.CLIPS["portrait"]


def test_default_output_dir_falls_back_when_read_only(tmp_path, monkeypatch):
    from pathlib import Path

    from video_frame_extractor import core

    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    try:
        out = core.default_output_dir(ro / "clip.mp4", "manual")
        if __import__("os").access(ro, __import__("os").W_OK):
            pytest.skip("running as root: directory still writable")
        assert out == Path(tmp_path / "home" / "Pictures" / "Video-Frame-Extractor" / "clip_frames" / "manual")
        assert core.default_output_dir(tmp_path / "clip.mp4", "manual") == tmp_path / "clip_frames" / "manual"
    finally:
        ro.chmod(0o755)
