"""Scene analysis: decide which vertical layout fits a clip best.

Three kinds of stream are common:

* **facecam** — gameplay with a webcam overlay in a corner (xQc, Speed playing
  GTA). Best layout: webcam panel on top, gameplay panel below.
* **fullcam** — IRL / just-chatting, the camera *is* the stream (Kai in his
  room). Best layout: a 9:16 crop that follows the streamer.
* **gameplay** — no visible person. Best layout: blurred-background fit.

Faces are found with OpenCV's YuNet DNN detector (handles turned and partly
covered faces, auto-downloaded once, ~230 KB) with a Haar-cascade fallback.
For facecams, the real overlay rectangle is located from *persistent* straight
edges: overlay borders stay put across frames while gameplay edges move.
"""

from __future__ import annotations

import logging
import math
import os
import statistics
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .ffmpeg import probe

logger = logging.getLogger(__name__)

try:
    import cv2  # type: ignore[import-untyped]
    import numpy as np  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - exercised when [smart] extra missing
    cv2 = None
    np = None

YUNET_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
YUNET_FILE = "face_detection_yunet_2023mar.onnx"

# Analysis runs on frames downscaled to this width (coords are scaled back).
_ANALYSIS_WIDTH = 960

# Output canvas
OUT_W, OUT_H = 1080, 1920


@dataclass
class Face:
    x: float
    y: float
    w: float
    h: float
    score: float = 1.0

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


@dataclass
class SceneAnalysis:
    """Result of :func:`analyze_scene` (all coordinates in source pixels)."""

    kind: str  # "facecam" | "fullcam" | "gameplay"
    width: int
    height: int
    confidence: float = 0.0
    detector: str = "none"
    cam_box: tuple[int, int, int, int] | None = None  # x, y, w, h of webcam overlay
    cam_box_refined: bool = False  # True when overlay borders were found
    subject_cx: float | None = None  # horizontal centre of the streamer (fullcam)
    faces_seen: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def position(self) -> str:
        if not self.cam_box:
            return "n/a"
        x, y, w, h = self.cam_box
        horiz = "left" if x + w / 2 < self.width / 2 else "right"
        vert = "top" if y + h / 2 < self.height / 2 else "bottom"
        return f"{vert}-{horiz}"


# ---------------------------------------------------------------------------
# Detector setup
# ---------------------------------------------------------------------------

def _model_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "clipmania" / "models"


def yunet_model_path(download: bool = True) -> Path | None:
    """Return the cached YuNet model, downloading it once if needed."""
    path = _model_dir() / YUNET_FILE
    if path.exists() and path.stat().st_size > 100_000:
        return path
    if not download:
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        with urllib.request.urlopen(YUNET_URL, timeout=30) as resp, open(tmp, "wb") as fh:
            fh.write(resp.read())
        if tmp.stat().st_size < 100_000:
            tmp.unlink(missing_ok=True)
            return None
        tmp.replace(path)
        return path
    except Exception as exc:  # network down, proxy, etc.
        logger.info("YuNet model download failed (%s); using Haar cascades", exc)
        return None


class _FaceDetector:
    """YuNet when available, else frontal + profile Haar cascades."""

    def __init__(self) -> None:
        self.kind = "none"
        self._yunet = None
        self._haar: list = []
        model = yunet_model_path() if hasattr(cv2, "FaceDetectorYN") else None
        if model is not None:
            try:
                self._yunet = cv2.FaceDetectorYN.create(str(model), "", (320, 320), 0.7, 0.3, 50)
                self.kind = "yunet"
                return
            except Exception as exc:
                logger.info("Could not load YuNet: %s", exc)
        if hasattr(cv2, "CascadeClassifier"):
            for name in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"):
                c = cv2.CascadeClassifier(cv2.data.haarcascades + name)
                if not c.empty():
                    self._haar.append(c)
            if self._haar:
                self.kind = "haar"

    def detect(self, frame) -> list[Face]:
        h, w = frame.shape[:2]
        if self._yunet is not None:
            self._yunet.setInputSize((w, h))
            _, out = self._yunet.detect(frame)
            if out is None:
                return []
            return [Face(float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[14])) for r in out]
        faces: list[Face] = []
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        min_size = max(16, int(h * 0.04))
        for c in self._haar:
            for (x, y, fw, fh) in c.detectMultiScale(gray, 1.1, 5, minSize=(min_size, min_size)):
                faces.append(Face(float(x), float(y), float(fw), float(fh)))
        return faces


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

def _read_samples(video_path: Path, duration: float, num_samples: int) -> list:
    cap = cv2.VideoCapture(str(video_path))
    frames = []
    if not cap.isOpened():
        return frames
    try:
        for i in range(num_samples):
            t = duration * (0.05 + 0.9 * i / max(1, num_samples - 1))
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, frame = cap.read()
            if ok and frame is not None:
                frames.append(frame)
    finally:
        cap.release()
    return frames


def _cluster(faces_per_frame: list[list[Face]], radius: float) -> list[list[Face]]:
    clusters: list[list[Face]] = []
    for faces in faces_per_frame:
        for f in faces:
            for cl in clusters:
                ccx = statistics.fmean(c.cx for c in cl)
                ccy = statistics.fmean(c.cy for c in cl)
                if math.hypot(f.cx - ccx, f.cy - ccy) <= radius:
                    cl.append(f)
                    break
            else:
                clusters.append([f])
    return clusters


def _median_face(cl: list[Face]) -> Face:
    return Face(
        statistics.median(f.x for f in cl),
        statistics.median(f.y for f in cl),
        statistics.median(f.w for f in cl),
        statistics.median(f.h for f in cl),
    )


def _in_corner_zone(f: Face, w: int, h: int) -> bool:
    """Webcam overlays live near the frame edges, not in the middle."""
    nx, ny = f.cx / w, f.cy / h
    return nx < 0.30 or nx > 0.70 or (f.h / h < 0.12 and (ny < 0.25 or ny > 0.75))


def _persistent_edges(gray_frames: list) -> tuple:
    """Median absolute Sobel gradients across frames — static lines survive."""
    gx = [np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)) for g in gray_frames]
    gy = [np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)) for g in gray_frames]
    return np.median(np.stack(gx), axis=0), np.median(np.stack(gy), axis=0)


def _best_border(strength, lo: int, hi: int, min_cover: float = 0.6) -> int | None:
    """Pick the most *continuous* static line in index range [lo, hi).

    ``strength`` is a 2-D array (positions x samples-along-the-line) of median
    gradient magnitude. Overlay borders are long unbroken lines, so we score
    each position by the fraction of its length that is clearly an edge.
    Face/hair/shoulder outlines are persistent too, but short.
    """
    lo, hi = max(0, lo), min(strength.shape[0], hi)
    if hi - lo < 2:
        return None
    seg = strength[lo:hi]
    thresh = max(float(np.percentile(strength, 90)), 8.0)
    cover = (seg > thresh).mean(axis=1)
    idx = int(np.argmax(cover))
    if float(cover[idx]) < min_cover:
        return None
    return lo + idx


def _refine_cam_box(face: Face, gray_frames: list, scale: float, w: int, h: int) -> tuple[tuple[int, int, int, int], bool]:
    """Find the webcam overlay rectangle around *face* (analysis-scale coords in, source coords out)."""
    fx, fy, fw, fh = face.x, face.y, face.w, face.h
    aw, ah = gray_frames[0].shape[1], gray_frames[0].shape[0]

    # Heuristic box: head-and-shoulders webcam framing (~16:9, face ~1/3 of width).
    hw = fw * 3.2
    hh = max(hw * 9 / 16, fh * 2.6)
    hx0 = fx + fw / 2 - hw / 2
    hy0 = fy + fh / 2 - hh * 0.42
    box = [hx0, hy0, hx0 + hw, hy0 + hh]

    found = 0
    if len(gray_frames) >= 3:
        mgx, mgy = _persistent_edges(gray_frames)
        # Lines are judged over a span well beyond the face, like a real border.
        y_lo, y_hi = int(max(0, fy - 0.8 * fh)), int(min(ah, fy + 1.8 * fh))
        x_lo, x_hi = int(max(0, fx - 0.8 * fw)), int(min(aw, fx + 1.8 * fw))
        cols = mgx[y_lo:y_hi].T          # (x, rows)
        rows = mgy[:, x_lo:x_hi]         # (y, cols)
        gap_x, gap_y = fw * 0.5, fh * 0.4
        left = _best_border(cols, int(fx - fw * 3), int(fx - gap_x))
        right = _best_border(cols, int(fx + fw + gap_x), int(fx + fw * 4))
        top = _best_border(rows, int(fy - fh * 2.5), int(fy - gap_y))
        bottom = _best_border(rows, int(fy + fh + gap_y), int(fy + fh * 4))
        for i, v in enumerate((left, top, right, bottom)):
            if v is not None:
                box[i] = float(v)
                found += 1
        # No border on a side next to the frame edge = overlay touches that edge.
        if left is None and fx < fw * 2:
            box[0] = 0
        if top is None and fy < fh * 2:
            box[1] = 0
        if right is None and aw - (fx + fw) < fw * 2:
            box[2] = aw
        if bottom is None and ah - (fy + fh) < fh * 2:
            box[3] = ah

    def to_src(b):
        x0 = max(0, int(b[0] * scale)); y0 = max(0, int(b[1] * scale))
        x1 = min(w, int(b[2] * scale)); y1 = min(h, int(b[3] * scale))
        return x0, y0, x1 - x0, y1 - y0

    out = to_src(box)
    bw_, bh_ = out[2] / scale, out[3] / scale
    # Sanity: room for head+shoulders, under ~40% of the frame.
    if out[2] * out[3] > 0.4 * w * h or bw_ < fw * 2.0 or bh_ < fh * 1.8:
        return to_src([hx0, hy0, hx0 + hw, hy0 + hh]), False
    return out, found >= 2


_MOTION_WIDTH = 480
_STATIC_STD = 8.0  # grey-level std over time below which a pixel counts as static
_MIN_FACE_FRAC = 0.03  # smaller faces are thumbnails / tiny emotes
_SURE_FACE_SCORE = 0.88  # chat emotes top out around 0.87 on YuNet


def _motion_map(frames: list):
    """Per-pixel temporal std of grey levels at a small fixed width."""
    h0, w0 = frames[0].shape[:2]
    mh = max(2, int(h0 * _MOTION_WIDTH / w0))
    stack = [cv2.cvtColor(cv2.resize(f, (_MOTION_WIDTH, mh)), cv2.COLOR_BGR2GRAY).astype(np.float32)
             for f in frames]
    return np.std(np.stack(stack), axis=0)


def _grow_static_box(sd, face: Face, k: float, min_static: float = 0.6):
    """Grow a rectangle out from the face while each new edge strip stays mostly static.

    Webcam overlays are a calm room next to busy gameplay, so growth stops at
    the overlay border. ``k`` maps source pixels to motion-map pixels.
    """
    static = (sd < _STATIC_STD).astype(np.uint8)
    # Fill the moving streamer inside the webcam (a person-sized hole) so the
    # overlay reads as one calm rectangle.
    ksz = max(3, int(1.5 * max(face.w, face.h) * k) | 1)
    static = cv2.morphologyEx(static, cv2.MORPH_CLOSE, np.ones((ksz, ksz), np.uint8)).astype(bool)
    mh, mw = static.shape
    x0 = max(0, int((face.x - 0.2 * face.w) * k)); x1 = min(mw, int((face.x + 1.2 * face.w) * k))
    y0 = max(0, int((face.y - 0.2 * face.h) * k)); y1 = min(mh, int((face.y + 1.2 * face.h) * k))
    look = max(2, int(0.25 * min(face.w, face.h) * k))  # step over the streamer's own movement

    def ok(strips) -> bool:
        return any(st.size and st.mean() >= min_static for st in strips)

    grew = True
    while grew:
        grew = False
        if x0 > 0 and ok([static[y0:y1, x0 - i] for i in range(1, min(look, x0) + 1)]):
            x0 -= 1; grew = True
        if x1 < mw and ok([static[y0:y1, x1 + i] for i in range(0, min(look, mw - x1))]):
            x1 += 1; grew = True
        if y0 > 0 and ok([static[y0 - i, x0:x1] for i in range(1, min(look, y0) + 1)]):
            y0 -= 1; grew = True
        if y1 < mh and ok([static[y1 + i, x0:x1] for i in range(0, min(look, mh - y1))]):
            y1 += 1; grew = True
    return x0 / k, y0 / k, (x1 - x0) / k, (y1 - y0) / k


def analyze_scene(video_path: Path, num_samples: int = 10) -> SceneAnalysis:
    """Classify a clip as facecam / fullcam / gameplay and locate the subject."""
    info = probe(video_path)
    w, h = info.width, info.height
    if cv2 is None or w <= 0 or h <= 0:
        return SceneAnalysis("gameplay", w, h, notes=["opencv unavailable"])

    detector = _FaceDetector()
    if detector.kind == "none":
        return SceneAnalysis("gameplay", w, h, notes=["no face detector available"])

    frames = _read_samples(video_path, info.duration or 30.0, num_samples)
    if not frames:
        return SceneAnalysis("gameplay", w, h, detector=detector.kind, notes=["no frames"])

    scale = w / _ANALYSIS_WIDTH if w > _ANALYSIS_WIDTH else 1.0
    small = [cv2.resize(f, (int(w / scale), int(h / scale))) if scale != 1.0 else f for f in frames]
    faces_per_frame = [[Face(f.x * scale, f.y * scale, f.w * scale, f.h * scale, f.score)
                        for f in detector.detect(s)] for s in small]
    min_face = _MIN_FACE_FRAC * h
    faces_per_frame = [[f for f in faces if f.h >= min_face] for faces in faces_per_frame]
    total = sum(len(f) for f in faces_per_frame)
    n = len(frames)
    sd = _motion_map(frames)
    static_frac = float((sd < _STATIC_STD).mean())
    base = SceneAnalysis("gameplay", w, h, detector=detector.kind, faces_seen=total)
    base.notes.append(f"static={static_frac:.2f}")
    if total == 0:
        return base

    clusters = _cluster(faces_per_frame, radius=0.12 * w)
    min_hits = max(2, math.ceil(0.3 * n))
    persistent = sorted((c for c in clusters if len(c) >= min_hits), key=len, reverse=True)

    # Webcam overlay on gameplay: a persistent corner face whose overlay box we can confirm.
    corner = [c for c in persistent if _in_corner_zone(_median_face(c), w, h)]
    for cl in corner:
        face = _median_face(cl)
        box, refined = None, False
        if static_frac < 0.5:
            k = sd.shape[1] / w
            bx, by, bw, bh = _grow_static_box(sd, face, k)
            if bw >= face.w * 1.8 and bh >= face.h * 1.5 and bw * bh <= 0.4 * w * h:
                box, refined = (int(bx), int(by), int(bw), int(bh)), True
        if not refined and statistics.median(f.score for f in cl) >= 0.84:
            grays = [cv2.cvtColor(sm, cv2.COLOR_BGR2GRAY) for sm in small]
            sface = Face(face.x / scale, face.y / scale, face.w / scale, face.h / scale)
            box, refined = _refine_cam_box(sface, grays, scale, w, h)
        if refined:
            return SceneAnalysis(
                "facecam", w, h, confidence=min(1.0, len(cl) / n), detector=detector.kind,
                cam_box=box, cam_box_refined=True, faces_seen=total, notes=base.notes,
            )
        base.notes.append("corner face without an overlay border")

    centre = [c for c in persistent if c not in corner]
    if len(persistent) >= 3:
        base.notes.append("group shot")
        return base
    # The camera is the stream (IRL / just chatting): follow the person.
    if centre:
        face = _median_face(centre[0])
        return SceneAnalysis(
            "fullcam", w, h, confidence=min(1.0, len(centre[0]) / n),
            detector=detector.kind, subject_cx=face.cx, faces_seen=total, notes=base.notes,
        )
    sure = [f for faces in faces_per_frame for f in faces if f.score >= _SURE_FACE_SCORE]
    if static_frac >= 0.5 and sure:
        # Static room camera where the face is often hidden (lying down, hand over face).
        return SceneAnalysis(
            "fullcam", w, h, confidence=0.5, detector=detector.kind,
            subject_cx=statistics.median(f.cx for f in sure), faces_seen=total,
            notes=base.notes + ["static camera"],
        )

    base.notes.append("faces not persistent")
    return base


# ---------------------------------------------------------------------------
# Crop planning (pure functions, unit-testable)
# ---------------------------------------------------------------------------

def _even(v: float) -> int:
    return max(2, int(v) // 2 * 2)


def fit_box_to_aspect(box: tuple[int, int, int, int], aspect: float, w: int, h: int) -> tuple[int, int, int, int]:
    """Shrink *box* to ``aspect`` (w/h) around its centre so scaling never distorts."""
    x, y, bw, bh = box
    cx, cy = x + bw / 2, y + bh / 2
    if bw / bh > aspect:
        bw = bh * aspect
    else:
        bh = bw / aspect
    bw, bh = _even(min(bw, w)), _even(min(bh, h))
    nx = min(max(0, cx - bw / 2), w - bw)
    ny = min(max(0, cy - bh / 2), h - bh)
    return (int(nx) // 2 * 2, int(ny) // 2 * 2, bw, bh)


def plan_stacked(scene: SceneAnalysis) -> dict:
    """Panel sizes and distortion-free crops for the facecam-over-gameplay layout."""
    w, h = scene.width, scene.height
    cx, cy, cw, ch = scene.cam_box or (0, 0, w // 3, h // 3)
    # Cam panel height follows the webcam's own shape, kept within 28–45% of the canvas.
    cam_panel = _even(min(max(OUT_W * ch / max(1, cw), OUT_H * 0.28), OUT_H * 0.45))
    game_panel = OUT_H - cam_panel

    cam = fit_box_to_aspect((cx, cy, cw, ch), OUT_W / cam_panel, w, h)

    gw = _even(min(w, h * OUT_W / game_panel))
    gx = (w - gw) / 2
    # Slide the gameplay crop away from the webcam so it isn't shown twice.
    cam_x0, cam_x1 = cx, cx + cw
    if gx < cam_x1 and gx + gw > cam_x0:
        if cam_x0 + cw / 2 < w / 2 and cam_x1 + gw <= w:
            gx = cam_x1
        elif cam_x1 > w / 2 and cam_x0 - gw >= 0:
            gx = cam_x0 - gw
    game = (int(gx) // 2 * 2, 0, gw, _even(h))

    def s(b):
        return f"{b[2]}:{b[3]}:{b[0]}:{b[1]}"

    return {
        "cam_crop": s(cam),
        "game_crop": s(game),
        "cam_height": cam_panel,
        "game_height": game_panel,
    }


def plan_face_crop(width: int, height: int, subject_cx: float | None) -> str:
    """9:16 crop ``w:h:x:y`` centred on the subject (frame centre if unknown)."""
    cw = _even(min(width, height * 9 / 16))
    centre = width / 2 if subject_cx is None else subject_cx
    x = int(min(max(0, centre - cw / 2), width - cw)) // 2 * 2
    return f"{cw}:{_even(height)}:{x}:0"
