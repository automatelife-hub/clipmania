"""A brand's look on video: its font, its accent colour and its corner mark.

This module only finds the files and does the arithmetic. FFmpeg draws the look in the
hook re-cut. It imports nothing from ``clipmania.brands`` (``clipmania.brands`` imports
``clipmania.processing.hook``, which uses this module).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "assets" / "brand"
FONT_FILE = "Anton-Regular.ttf"
PAPER = "#F7F5F0"
INK = "#0C0C11"
FONT_SIZE = 96
BORDER = 8
# Corner mark on a 1080 x 1920 frame: width, distance from the left edge, bottom edge.
MARK_WIDTH, MARK_LEFT, MARK_BOTTOM = 340, 48, 1400


@dataclass(frozen=True)
class BrandLook:
    accent: str  # "#RRGGBB"
    font: Path
    mark: Path


FONT_SIGNATURES = (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def find_brand_look(key: str, accent: str, assets: Path = ASSETS) -> tuple[BrandLook | None, str | None]:
    """The look for a brand, or ``(None, reason)`` when a file is missing or is not what it claims.

    No accent means the plain look: ``(None, None)``, nothing to explain. Never raises for a
    file problem.
    """
    if not accent:
        return None, None
    font = assets / FONT_FILE
    mark = assets / f"mark_{key}.png"
    checks = ((font, FONT_SIGNATURES, "is not a font file"), (mark, (PNG_SIGNATURE,), "is not a PNG image"))
    for path, _, _ in checks:
        try:
            if not path.is_file():
                return None, f"{path.name} is missing from {assets}"
        except OSError:
            return None, f"{path.name} in {assets} could not be read"
    for path, signatures, problem in checks:
        try:
            with path.open("rb") as handle:
                head = handle.read(8)
        except OSError:
            return None, f"{path.name} in {assets} could not be read"
        if not head.startswith(signatures):
            return None, f"{path.name} in {assets} {problem}"
    return BrandLook(accent=accent, font=font, mark=mark), None


def mark_place(width: int, height: int) -> tuple[int, int, int]:
    """Mark width, left x and bottom y for a frame of this size."""
    return (round(MARK_WIDTH * width / 1080),
            round(MARK_LEFT * width / 1080),
            round(MARK_BOTTOM * height / 1920))


def ffmpeg_color(hex_color: str) -> str:
    """``#FFD23F`` as FFmpeg writes it, ``0xFFD23F``."""
    return "0x" + hex_color.lstrip("#")
