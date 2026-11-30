import json
import shutil
import subprocess

import cv2
import numpy as np
import pytest

from video_frame_extractor import core

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg needed to make the fixture")


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    """3 s, 10 fps, 64x48; luma 16+7*N (limited range), so RGB grey = N*7*255/219."""
    d = tmp_path_factory.mktemp("v")
    path = d / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
         "color=c=black:s=64x48:r=10:d=3,geq=lum='16+N*7':cb=128:cr=128",
         "-c:v", "libx264", "-g", "12", "-pix_fmt", "yuv420p", "-qp", "0", str(path)],
        check=True,
    )
    return path


def level(n):
    return n * 7 * 255 / 219


def brightness(frame):
    return float(np.mean(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)))


def test_info(video):
    s = core.VideoSource(video)
    assert s.info.frame_count == 30
    assert s.info.fps == pytest.approx(10)
    assert (s.info.width, s.info.height) == (64, 48)


@pytest.mark.parametrize("order", [[5, 6, 7], [29, 3, 17, 0, 11]])
def test_read_at_is_frame_accurate(video, order):
    s = core.VideoSource(video)
    for i in order:
        assert brightness(s.read_at(i)) == pytest.approx(level(i), abs=3)


def test_select_frames(video):
    info = core.VideoSource(video).info
    assert core.select_frames(info, "every_n_frames", 10) == [0, 10, 20]
    assert core.select_frames(info, "every_n_seconds", 1.5) == [0, 15]
    assert core.select_frames(info, "evenly_spaced", 4) == [0, 10, 19, 29]
    assert core.select_frames(info, "every_n_frames", 5, start=12, end=22) == [12, 17, 22]
    r = core.select_frames(info, "random", 5, seed=1)
    assert r == core.select_frames(info, "random", 5, seed=1) and len(r) == 5


def test_batch_and_manifest(video, tmp_path):
    s = core.VideoSource(video)
    out, files = core.run_batch(s, "every_n_frames", 7, tmp_path / "b")
    assert len(files) == 5
    m = json.loads((out / "manifest.json").read_text())
    assert m["source_sha256"] == core.sha256_file(video)
    assert [f["frame_number"] for f in m["frames"]] == [0, 7, 14, 21, 28]
    assert m["frames"][1]["timestamp_s"] == pytest.approx(0.7)
    img = cv2.imread(str(out / m["frames"][2]["file"]))
    assert brightness(img) == pytest.approx(level(14), abs=3)


def test_manual_saves_append(video, tmp_path):
    s = core.VideoSource(video)
    core.save_single(s, 3, tmp_path)
    core.save_single(s, 9, tmp_path)
    core.save_single(s, 3, tmp_path)  # re-save replaces, no duplicate
    m = json.loads((tmp_path / "manifest.json").read_text())
    assert [f["frame_number"] for f in m["frames"]] == [3, 9]


def test_timecodes():
    assert core.format_timecode(3723.5) == "01:02:03.500"
    assert core.parse_timecode("01:02:03.5") == pytest.approx(3723.5)
    assert core.parse_timecode("1:30") == 90
    assert core.parse_timecode("12.25") == 12.25


def test_crop_single_and_batch(video, tmp_path):
    s = core.VideoSource(video)
    p = core.save_single(s, 4, tmp_path / "m", crop=(10, 8, 20, 12))
    img = cv2.imread(str(p))
    assert img.shape[:2] == (12, 20)
    assert "_crop10-8-20x12" in p.name
    m = json.loads((tmp_path / "m" / "manifest.json").read_text())
    assert m["frames"][0]["crop"] == {"x": 10, "y": 8, "w": 20, "h": 12}
    # crop past the edge is clamped to the frame
    out, files = core.run_batch(s, "every_n_frames", 15, tmp_path / "b", crop=(50, 40, 100, 100))
    assert cv2.imread(str(files[0])).shape[:2] == (8, 14)
    assert core.parse_crop("1,2,3x4") == (1, 2, 3, 4)


def test_audio_peaks(tmp_path):
    import shutil
    import subprocess

    from video_frame_extractor import core

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    clip = tmp_path / "av.mp4"
    # 2 s: loud tone for the first second, quiet for the second
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:size=64x64:rate=25:duration=2",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2,volume='if(lt(t,1),1,0.1)':eval=frame",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)],
        check=True,
    )
    peaks = core.audio_peaks(clip)
    assert peaks is not None and abs(len(peaks) - 2 * core.PEAK_RATE) <= 5
    assert peaks[20:80].mean() > 4 * peaks[120:180].mean()
    silent = tmp_path / "silent.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip), "-an", "-c", "copy", str(silent)], check=True)
    assert core.audio_peaks(silent) is None


def test_caption_wraps_and_extends_image():
    import numpy as np

    from video_frame_extractor import core

    img = np.zeros((200, 300, 3), np.uint8)
    out = core.add_caption(img, ["short", "a much longer caption line " * 4])
    assert out.shape[1] == 300 and out.shape[0] > 200
    assert (out[:200] == 0).all()  # the picture itself is untouched
    assert (out[200:] == 255).any()  # white strip below


def test_projects_create_and_output_dir(tmp_path, monkeypatch):
    from pathlib import Path

    from video_frame_extractor import projects

    monkeypatch.setenv("VFE_CONFIG_DIR", str(tmp_path / "cfg"))
    p = projects.create(tmp_path / "base", "Flat 3 / inspection")
    assert p.name == "Flat-3-inspection" and projects.is_project(p)
    assert projects.name(p) == "Flat 3 / inspection"
    assert projects.list_projects(tmp_path / "base") == [p]
    assert projects.output_dir(p, Path("/x/clip.mp4"), "manual") == p / "clip" / "manual"
    s = projects.load_settings()
    s.overlay, s.project = True, str(p)
    projects.save_settings(s)
    assert projects.load_settings().overlay is True
