#!/usr/bin/env python3
"""Build AutoResearch.icns from the checked-in source PNG without redrawing it."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ROOT / "Resources"
SOURCE_PNG = RESOURCES / "AutoResearchIcon.png"
ICONSET = RESOURCES / "AutoResearch.iconset"
ICNS = RESOURCES / "AutoResearch.icns"


def main() -> None:
    if not SOURCE_PNG.exists():
        raise FileNotFoundError(f"missing source icon PNG: {SOURCE_PNG}")

    RESOURCES.mkdir(parents=True, exist_ok=True)
    source = Image.open(SOURCE_PNG).convert("RGBA")

    if ICONSET.exists():
        shutil.rmtree(ICONSET)
    ICONSET.mkdir()

    sizes = [
        (16, "icon_16x16.png"),
        (32, "icon_16x16@2x.png"),
        (32, "icon_32x32.png"),
        (64, "icon_32x32@2x.png"),
        (128, "icon_128x128.png"),
        (256, "icon_128x128@2x.png"),
        (256, "icon_256x256.png"),
        (512, "icon_256x256@2x.png"),
        (512, "icon_512x512.png"),
        (1024, "icon_512x512@2x.png"),
    ]
    for pixels, name in sizes:
        source.resize((pixels, pixels), Image.Resampling.LANCZOS).save(ICONSET / name)

    subprocess.run(["iconutil", "-c", "icns", str(ICONSET), "-o", str(ICNS)], check=True)
    shutil.rmtree(ICONSET)
    print(f"Wrote {ICNS}")


if __name__ == "__main__":
    main()
