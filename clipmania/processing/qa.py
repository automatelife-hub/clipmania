"""Visual QA for finished clips.

An audio spike says the streamer got loud, not that the picture is worth posting. The
common miss is a gameplay panel with nothing in it: the streamer blurred the game
(censored scenes), sat on a pause or loading screen, or the feed dropped. Those panels
are smooth almost everywhere, so the check looks at fine detail block by block and
takes the median. A few sharp overlays (alerts, a logo) cannot rescue a blank panel.
"""

from __future__ import annotations

import logging
import statistics
from pathlib import Path

logger = logging.getLogger(__name__)

try:
    import cv2  # type: ignore[import-untyped]
    import numpy as np  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - exercised when [smart] extra missing
    cv2 = None
    np = None

# Real gameplay measures 36+ (dark night scenes) and usually 120+.
# Blurred or paused panels measure 2-4.
MIN_PANEL_DETAIL = 10.0
_ANALYSIS_WIDTH = 360


def gameplay_region(layout_used: str | None, cam_height: int = 720, height: int = 1920) -> tuple[float, float]:
    """Vertical span (top, bottom as 0-1 fractions) that holds the gameplay.

    Stacked clips keep the facecam in the top panel, so only the lower panel is
    judged. Other layouts are judged whole.
    """
    if layout_used == "vertical-stacked":
        return cam_height / height, 1.0
    return 0.0, 1.0


def block_detail(gray, grid: int = 6) -> float:
    """Median Laplacian variance over a *grid* x *grid* split of a grayscale frame."""
    lap = cv2.Laplacian(gray, cv2.CV_64F)
    h, w = gray.shape[:2]
    blocks = [
        float(lap[r * h // grid:(r + 1) * h // grid, c * w // grid:(c + 1) * w // grid].var())
        for r in range(grid)
        for c in range(grid)
    ]
    return float(statistics.median(blocks))


def panel_detail(
    video_path: Path,
    top: float = 0.0,
    bottom: float = 1.0,
    samples: int = 9,
    grid: int = 6,
) -> float | None:
    """Median block detail of a clip's panel across *samples* evenly spaced frames.

    Returns None when OpenCV is missing or no frame could be read.
    """
    if cv2 is None:
        return None
    cap = cv2.VideoCapture(str(video_path))
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
        if total <= 0:
            return None
        values: list[float] = []
        for i in range(samples):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (i + 0.5) / samples))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            h = frame.shape[0]
            roi = frame[int(h * top):max(int(h * top) + 1, int(h * bottom))]
            gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
            new_h = max(grid, int(_ANALYSIS_WIDTH * gray.shape[0] / gray.shape[1]))
            gray = cv2.resize(gray, (_ANALYSIS_WIDTH, new_h), interpolation=cv2.INTER_AREA)
            values.append(block_detail(gray, grid))
    finally:
        cap.release()
    return round(statistics.median(values), 1) if values else None


def check_clip(
    video_path: Path,
    layout_used: str | None = None,
    min_detail: float = MIN_PANEL_DETAIL,
) -> dict:
    """QA verdict for a clip: ``{"passed", "issues", "panel_detail"}``.

    A clip passes when it cannot be measured (no OpenCV, unreadable file); QA only
    rejects on evidence.
    """
    top, bottom = gameplay_region(layout_used)
    detail = panel_detail(Path(video_path), top, bottom)
    issues: list[str] = []
    if detail is not None and detail < min_detail:
        issues.append("blank_gameplay")
    return {"passed": not issues, "issues": issues, "panel_detail": detail}
