"""docs_webp.py makes an animated WebP that fits the pre-commit limit (§58).

    uv run --no-project --with pillow --with pytest pytest code/bench/harness/test_docs_webp.py
"""

import os
import subprocess
import sys

from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import docs_webp  # noqa: E402


def test_a_video_becomes_an_animated_webp_under_the_limit(tmp_path):
    mp4 = tmp_path / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x800:rate=25:duration=2",
         "-pix_fmt", "yuv420p", str(mp4)],
        check=True,
    )
    out = docs_webp.webp(str(mp4))
    assert out == str(tmp_path / "clip.webp")
    assert os.path.getsize(out) <= docs_webp.LIMIT
    with Image.open(out) as image:
        assert image.format == "WEBP"
        assert image.size == (docs_webp.WIDTH, 600)
        assert image.n_frames == 2 * docs_webp.FPS
        assert image.info["loop"] == 0
