"""The guide's moving pictures: each docs video as an animated WebP (§58).

    uv run --no-project --with pillow python3 harness/docs_webp.py <video.mp4> [...]

GitHub plays no video inside a Markdown page, but it shows an animated image,
so the guide shows the WebP and links it to the MP4. 960 px at 6 fps keeps the
captions readable; the quality steps down until the file fits the 1 MB
pre-commit limit. Pillow rather than ffmpeg: Homebrew's ffmpeg has no WebP
encoder.
"""

import glob
import os
import subprocess
import sys
import tempfile

from PIL import Image

FPS, WIDTH, LIMIT = 6, 960, 1_000_000


def webp(mp4: str) -> str:
    out = mp4.removesuffix(".mp4") + ".webp"
    with tempfile.TemporaryDirectory() as frames_dir:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-i", mp4, "-vf", f"fps={FPS},scale={WIDTH}:-2:flags=lanczos",
             f"{frames_dir}/f%05d.png"],
            check=True,
        )
        frames = [Image.open(f).convert("RGB") for f in sorted(glob.glob(f"{frames_dir}/f*.png"))]
    for quality in (40, 32, 24, 16):
        frames[0].save(out, save_all=True, append_images=frames[1:], duration=round(1000 / FPS), loop=0,
                       quality=quality, method=6)
        if os.path.getsize(out) <= LIMIT:
            return out
    raise SystemExit(f"{out}: over {LIMIT} bytes even at quality {quality}; shorten the video")


if __name__ == "__main__":
    for path in sys.argv[1:]:
        print(webp(path), os.path.getsize(path.removesuffix(".mp4") + ".webp"))
