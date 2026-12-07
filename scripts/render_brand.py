"""Render the brand PNGs from docs/brand and the README banner from docs/banner.svg.

Home Assistant serves custom integration brand images from the integration's
``brand`` folder: icon 256 px (512 px for @2x), logo 128 px high (256 px for @2x).
Without a dark icon, the dark theme falls back to the icon. Needs ``resvg`` on PATH.

Usage: python scripts/render_brand.py
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SOURCES = DOCS / "brand"
BRAND = ROOT / "custom_components" / "entity_failover" / "brand"

# (source svg, output file, resvg size flag, size)
RENDERS = (
    ("icon.svg", "icon.png", "-w", 256),
    ("icon.svg", "icon@2x.png", "-w", 512),
    ("logo.svg", "logo.png", "-h", 128),
    ("logo.svg", "logo@2x.png", "-h", 256),
    ("dark_logo.svg", "dark_logo.png", "-h", 128),
    ("dark_logo.svg", "dark_logo@2x.png", "-h", 256),
)


def main() -> None:
    """Render every brand image and the banner."""
    resvg = shutil.which("resvg")
    if resvg is None:
        msg = "resvg not found on PATH"
        raise SystemExit(msg)
    BRAND.mkdir(exist_ok=True)
    jobs = [(SOURCES, SOURCES / s, BRAND / t, flag, size) for s, t, flag, size in RENDERS]
    jobs.append((DOCS, DOCS / "banner.svg", DOCS / "banner.png", "-w", 1280))
    for resources, svg, out, flag, size in jobs:
        subprocess.run(  # noqa: S603 - fixed argv built from repository paths
            [resvg, "--resources-dir", str(resources), flag, str(size), str(svg), str(out)],
            check=True,
        )
        print(f"{out.relative_to(ROOT)}")  # noqa: T201 - CLI output


if __name__ == "__main__":
    main()
