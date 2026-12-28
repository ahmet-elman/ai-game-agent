"""Açık Google Chrome sekmelerine CDP/X11 üzerinden bağlanan ve 8x8 tahta algılayan köprü."""

import base64
from dataclasses import dataclass
import io
import json
import time
from typing import Any, Dict, List, Optional, Tuple

import mss
import numpy as np
from PIL import Image, ImageDraw
import requests
import websocket
from Xlib import X, XK, display
from Xlib.ext import xtest
from Xlib.protocol import event as xevent

from config import LATEST_BOARD_PATH, LATEST_GRID_PATH, LATEST_SCREEN_PATH, ensure_dirs


class FailSafeError(RuntimeError):
    """Kullanıcı fareyi sol üst köşeye çektiğinde tetiklenen acil durdurma hatası."""


@dataclass
class ChromeTarget:
    source: str  # "cdp" veya "x11"
    target_id: str
    title: str
    url: str = ""
    ws_url: str = ""
    window_id: Optional[int] = None
    rect: Optional[Dict[str, int]] = None

    @property
    def label(self) -> str:
        prefix = "[CDP Sekme]" if self.source == "cdp" else "[X11 Chrome]"
        short_title = (self.title or "Google Chrome")[:64]
        if self.rect:
            return f"{prefix} {short_title} ({self.rect['width']}x{self.rect['height']})"
        return f"{prefix} {short_title}"


class CDPSession:
    """Chrome DevTools Protocol WebSocket oturumu (ekran, konsol hatası, girdi)."""

    def __init__(self, ws_url: str) -> None:
        self.ws_url = ws_url
        self._ws: Optional[websocket.WebSocket] = None
        self._cmd_id = 0
        self.console_errors: List[str] = []
        self._viewport_size: Tuple[int, int] = (1280, 720)
        self._connect()

    def _connect(self) -> None:
        self._ws = websocket.create_connection(self.ws_url, timeout=5.0)
        self.send("Runtime.enable")
        self.send("Log.enable")
        self.send("Page.enable")

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None

    def _handle_event(self, msg: Dict[str, Any]) -> None:
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if method == "Runtime.consoleAPICalled":
            msg_type = params.get("type", "")
            if msg_type in ("error", "warning"):
                args = params.get("args") or []
                parts = [str(a.get("value") or a.get("description") or "") for a in args]
                text = " ".join(p for p in parts if p).strip()
                if text:
                    self.console_errors.append(f"[console.{msg_type}] {text[:240]}")
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            exc_text = details.get("text") or ""
            exc_obj = details.get("exception") or {}
            desc = exc_obj.get("description") or exc_text
            if desc:
                self.console_errors.append(f"[JS Exception] {str(desc)[:240]}")
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            if entry.get("level") in ("error", "warning"):
                self.console_errors.append(
                    f"[Log.{entry.get('level')}] {str(entry.get('text', ''))[:240]}"
                )
        if len(self.console_errors) > 50:
            self.console_errors = self.console_errors[-30:]

    def send(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if self._ws is None:
            self._connect()
        assert self._ws is not None
        self._cmd_id += 1
        cid = self._cmd_id
        payload = {"id": cid, "method": method, "params": params or {}}
        self._ws.send(json.dumps(payload))
        deadline = time.time() + 6.0
        while time.time() < deadline:
            raw = self._ws.recv()
            data = json.loads(raw)
            if "id" in data and data["id"] == cid:
                if "error" in data:
                    raise RuntimeError(f"CDP {method} hatası: {data['error']}")
                return data.get("result") or {}
            if "method" in data:
                self._handle_event(data)
        raise TimeoutError(f"CDP {method} zaman aşımına uğradı.")

    def pop_errors(self) -> List[str]:
        """Birikmiş yeni konsol hatalarını döndürür."""
        if self._ws is not None:
            self._ws.settimeout(0.05)
            try:
                while True:
                    raw = self._ws.recv()
                    data = json.loads(raw)
                    if "method" in data:
                        self._handle_event(data)
            except Exception:
                pass
            finally:
                self._ws.settimeout(5.0)
        return list(self.console_errors[-10:])

    def capture_image(self) -> Image.Image:
        metrics = self.send("Page.getLayoutMetrics")
        layout_vp = metrics.get("cssLayoutViewport") or metrics.get("layoutViewport") or {}
        vw = int(layout_vp.get("clientWidth") or 1280)
        vh = int(layout_vp.get("clientHeight") or 720)
        self._viewport_size = (max(1, vw), max(1, vh))

        res = self.send("Page.captureScreenshot", {"format": "jpeg", "quality": 88})
        img_bytes = base64.b64decode(res["data"])
        return Image.open(io.BytesIO(img_bytes)).convert("RGB")

    def _to_px(self, nx: float, ny: float) -> Tuple[float, float]:
        vw, vh = self._viewport_size
        return (nx / 1000.0 * vw, ny / 1000.0 * vh)

    def click(self, nx: float, ny: float, clicks: int = 1) -> None:
        px, py = self._to_px(nx, ny)
        for i in range(clicks):
            self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": px, "y": py})
            self.send(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": px, "y": py, "button": "left", "clickCount": 1},
            )
            time.sleep(0.018)
            self.send(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": px, "y": py, "button": "left", "clickCount": 1},
            )
            if i + 1 < clicks:
                time.sleep(0.025)

    def drag(self, nx1: float, ny1: float, nx2: float, ny2: float, duration: float = 0.16) -> None:
        x1, y1 = self._to_px(nx1, ny1)
        x2, y2 = self._to_px(nx2, ny2)
        self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x1, "y": y1})
        self.send(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x1, "y": y1, "button": "left", "clickCount": 1},
        )
        cx, cy = x1, y1
        try:
            time.sleep(0.025)
            steps = 10
            step_sleep = max(0.008, duration / steps)
            for i in range(1, steps + 1):
                t = i / steps
                cx = x1 + (x2 - x1) * t
                cy = y1 + (y2 - y1) * t
                self.send(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseMoved", "x": cx, "y": cy, "button": "left"},
                )
                time.sleep(step_sleep)
            time.sleep(0.02)
        finally:
            try:
                self.send(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1},
                )
            except Exception:
                pass

    def press_key(self, key_name: str) -> None:
        key_map = {
            "enter": ("Enter", 13),
            "return": ("Enter", 13),
            "space": (" ", 32),
            "escape": ("Escape", 27),
            "esc": ("Escape", 27),
            "tab": ("Tab", 9),
            "backspace": ("Backspace", 8),
            "up": ("ArrowUp", 38),
            "down": ("ArrowDown", 40),
            "left": ("ArrowLeft", 37),
            "right": ("ArrowRight", 39),
        }
        key_val, vk = key_map.get(key_name.lower(), (key_name, 0))
        self.send(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": key_val, "windowsVirtualKeyCode": vk},
        )
        time.sleep(0.018)
        self.send(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": key_val, "windowsVirtualKeyCode": vk},
        )

    def type_text(self, text: str) -> None:
        self.send("Input.insertText", {"text": text})


def _find_peaks_1d(profile: np.ndarray, min_val: float, min_dist: int = 12) -> List[int]:
    peaks: List[int] = []
    n = len(profile)
    for i in range(1, n - 1):
        v = float(profile[i])
        if v >= min_val and v >= float(profile[i - 1]) and v >= float(profile[i + 1]):
            if peaks and i - peaks[-1] < min_dist:
                if v > float(profile[peaks[-1]]):
                    peaks[-1] = i
            else:
                peaks.append(i)
    return peaks


def _best_9_grid_lines(
    edge_strength: np.ndarray, is_x: bool, other_dim: int, min_span: int
) -> List[Tuple[float, int, int, float, List[int]]]:
    strong_1d = edge_strength.sum(axis=0 if is_x else 1)
    min_line = max(18.0, other_dim * 0.16)
    peaks = _find_peaks_1d(strong_1d, min_val=min_line, min_dist=12)
    cands: List[Tuple[float, int, int, float, List[int]]] = []
    for i in range(len(peaks)):
        for j in range(i + 1, len(peaks)):
            span = peaks[j] - peaks[i]
            if span < min_span:
                continue
            step = span / 8.0
            if step < 14.0:
                continue
            tol = max(2, int(round(step * 0.08)))
            lines: List[int] = []
            ok = True
            score = 0.0
            for k in range(9):
                target = int(round(peaks[i] + k * step))
                lo = max(0, target - tol)
                hi = min(len(strong_1d) - 1, target + tol)
                if hi < lo:
                    ok = False
                    break
                sub = strong_1d[lo : hi + 1]
                best_off = int(np.argmax(sub))
                val = float(sub[best_off])
                if val < min_line * 0.60:
                    ok = False
                    break
                lines.append(lo + best_off)
                score += val
            if ok:
                cands.append((score / 9.0, peaks[i], peaks[j], step, lines))
    cands.sort(key=lambda t: t[0], reverse=True)
    return cands[:20]


def _cell_corner_median(gray: np.ndarray, cx0: int, cy0: int, cx1: int, cy1: int) -> float:
    pw = max(1, int((cx1 - cx0) * 0.16))
    ph = max(1, int((cy1 - cy0) * 0.16))
    mx = max(1, int((cx1 - cx0) * 0.08))
    my = max(1, int((cy1 - cy0) * 0.08))
    patches = [
        gray[cy0 + my : cy0 + my + ph, cx0 + mx : cx0 + mx + pw],
        gray[cy0 + my : cy0 + my + ph, cx1 - mx - pw : cx1 - mx],
        gray[cy1 - my - ph : cy1 - my, cx0 + mx : cx0 + mx + pw],
        gray[cy1 - my - ph : cy1 - my, cx1 - mx - pw : cx1 - mx],
    ]
    valid = [p.ravel() for p in patches if p.size > 0]
    if not valid:
        return 0.0
    return float(np.median(np.concatenate(valid)))


def detect_board_8x8(image: Image.Image) -> Optional[Dict[str, Any]]:
    """Görüntüdeki 8x8 satranç (checkerboard) veya düz çizgili dama tahtasını piksel hassasiyetle bulur."""
    orig_w, orig_h = image.size
    scale = 1.0
    if orig_w > 1280:
        scale = 1280.0 / orig_w
        work = image.resize((1280, max(1, int(round(orig_h * scale)))), Image.Resampling.BILINEAR)
    else:
        work = image

    arr = np.asarray(work.convert("RGB"), dtype=np.float32)
    h, w, _ = arr.shape
    gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    dx = np.max(np.abs(np.diff(arr, axis=1)), axis=2)
    dy = np.max(np.abs(np.diff(arr, axis=0)), axis=2)
    ex = (dx > 12).astype(np.float32)
    ey = (dy > 12).astype(np.float32)

    min_span = max(110, int(min(w, h) * 0.26))
    xcands = _best_9_grid_lines(ex, True, h, min_span)
    ycands = _best_9_grid_lines(ey, False, w, min_span)
    if not xcands or not ycands:
        return None

    even_mask = np.fromfunction(lambda r, c: (r + c) % 2 == 0, (8, 8))
    best: Optional[Dict[str, Any]] = None

    for _, x0, x1, xstep, xlines in xcands:
        for _, y0, y1, ystep, ylines in ycands:
            if not (0.90 <= xstep / ystep <= 1.10):
                continue
            bw = x1 - x0
            bh = y1 - y0
            v_hits = [
                float(ex[y0:y1, max(0, lx - 1) : min(w - 1, lx + 2)].max(axis=1).mean())
                for lx in xlines
            ]
            h_hits = [
                float(ey[max(0, ly - 1) : min(h - 1, ly + 2), x0:x1].max(axis=0).mean())
                for ly in ylines
            ]
            v_cov = float(np.mean(v_hits))
            h_cov = float(np.mean(h_hits))
            if v_cov < 0.55 or h_cov < 0.55:
                continue

            mat = np.zeros((8, 8), dtype=np.float32)
            for r in range(8):
                for c in range(8):
                    mat[r, c] = _cell_corner_median(
                        gray, xlines[c], ylines[r], xlines[c + 1], ylines[r + 1]
                    )

            even_med = float(np.median(mat[even_mask]))
            odd_med = float(np.median(mat[~even_mask]))
            contrast = abs(even_med - odd_med)

            # Her satır ve her sütunda açık/koyu farkı (1 kare kaymayı önler)
            row_contrasts = [
                abs(float(np.median(mat[r, even_mask[r]]) - np.median(mat[r, ~even_mask[r]])))
                for r in range(8)
            ]
            col_contrasts = [
                abs(float(np.median(mat[even_mask[:, c], c]) - np.median(mat[~even_mask[:, c], c])))
                for c in range(8)
            ]
            min_rc = min(row_contrasts)
            min_cc = min(col_contrasts)
            all_iqr = float(np.percentile(mat.ravel(), 75) - np.percentile(mat.ravel(), 25))

            if contrast >= 18.0 and min_rc >= 15.0 and min_cc >= 15.0:
                btype = "chess"
                score = (v_cov + h_cov) * 60.0 + contrast + min_rc + min_cc + min(bw, bh) * 0.1
                top_mid = float(np.median(gray[ylines[0] : ylines[2], x0:x1]))
                bot_mid = float(np.median(gray[ylines[6] : ylines[8], x0:x1]))
                orientation = "white" if bot_mid >= top_mid else "black"
            elif contrast < 18.0 and all_iqr < 18.0 and min(v_hits) >= 0.72 and min(h_hits) >= 0.72:
                btype = "checkers"
                score = (v_cov + h_cov) * 60.0 + min(v_hits) * 40.0 + min(h_hits) * 40.0 + min(bw, bh) * 0.1
                orientation = "white"
            else:
                continue

            if best is None or score > best["score"]:
                best = {
                    "type": btype,
                    "score": round(score, 2),
                    "orientation": orientation,
                    "norm": (x0 / w, y0 / h, x1 / w, y1 / h),
                    "box_orig": (
                        int(round(x0 / scale)),
                        int(round(y0 / scale)),
                        int(round(x1 / scale)),
                        int(round(y1 / scale)),
                    ),
                    "xlines_norm": [lx / w for lx in xlines],
                    "ylines_norm": [ly / h for ly in ylines],
                    "contrast": round(contrast, 1),
                    "v_cov": round(v_cov, 2),
                    "h_cov": round(h_cov, 2),
                }

    return best



def _verify_cached_board(
    image: Image.Image, cached: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Önceki 8x8 tahta ızgarası hâlâ geçerliyse yalnızca şerit/köşe okuyarak ~3 ms'de doğrular."""
    xlines_norm = cached.get("xlines_norm")
    ylines_norm = cached.get("ylines_norm")
    if not xlines_norm or not ylines_norm or len(xlines_norm) != 9 or len(ylines_norm) != 9:
        return None
    w, h = image.size
    xlines = [max(0, min(w - 1, int(round(x * w)))) for x in xlines_norm]
    ylines = [max(0, min(h - 1, int(round(y * h)))) for y in ylines_norm]
    x0, x1 = xlines[0], xlines[-1]
    y0, y1 = ylines[0], ylines[-1]
    if x1 - x0 < 100 or y1 - y0 < 100:
        return None

    arr = np.asarray(image, dtype=np.float32)
    btype = cached.get("type", "chess")
    if btype == "chess":
        even_mask = np.fromfunction(lambda r, c: (r + c) % 2 == 0, (8, 8))
        mat = np.zeros((8, 8), dtype=np.float32)
        for r in range(8):
            ry0, ry1 = ylines[r], ylines[r + 1]
            ch = ry1 - ry0
            ph = max(1, int(ch * 0.16))
            my = max(1, int(ch * 0.08))
            for c in range(8):
                rx0, rx1 = xlines[c], xlines[c + 1]
                cw = rx1 - rx0
                pw = max(1, int(cw * 0.16))
                mx = max(1, int(cw * 0.08))
                p0 = arr[ry0 + my : ry0 + my + ph, rx0 + mx : rx0 + mx + pw]
                p1 = arr[ry1 - my - ph : ry1 - my, rx1 - mx - pw : rx1 - mx]
                vals = []
                if p0.size:
                    vals.append(0.299 * p0[:, :, 0] + 0.587 * p0[:, :, 1] + 0.114 * p0[:, :, 2])
                if p1.size:
                    vals.append(0.299 * p1[:, :, 0] + 0.587 * p1[:, :, 1] + 0.114 * p1[:, :, 2])
                mat[r, c] = float(np.median(np.concatenate([v.ravel() for v in vals]))) if vals else 0.0
        contrast = abs(float(np.median(mat[even_mask])) - float(np.median(mat[~even_mask])))
        if contrast < 16.0:
            return None
        row_ok = all(
            abs(float(np.median(mat[r, even_mask[r]]) - np.median(mat[r, ~even_mask[r]]))) >= 13.0
            for r in range(8)
        )
        col_ok = all(
            abs(float(np.median(mat[even_mask[:, c], c]) - np.median(mat[~even_mask[:, c], c]))) >= 13.0
            for c in range(8)
        )
        if not (row_ok and col_ok):
            return None
        top_mid = float(np.median(arr[ylines[0] : ylines[2] : 4, x0:x1:4, 1]))
        bot_mid = float(np.median(arr[ylines[6] : ylines[8] : 4, x0:x1:4, 1]))
        # Oyun sonlarında boş tahtanın rengi yönü tersine çevirmesin: kararlılıkta mevcut yönü koru
        prev_orient = cached.get("orientation")
        if prev_orient in ("white", "black") and abs(bot_mid - top_mid) < 15.0:
            orientation = prev_orient
        else:
            orientation = "white" if bot_mid >= top_mid else "black"
    else:
        sub = arr[y0:y1:2, x0:x1:2]
        dx = np.max(np.abs(np.diff(sub, axis=1)), axis=2)
        if float(np.mean(dx > 12)) < 0.04:
            return None
        orientation = cached.get("orientation", "white")

    # Yalnızca 3 dikey ve 3 yatay ince şerit üzerinde kenar doğrulaması (tüm kare diff yok!)
    v_hits = []
    for lx in (xlines[0], xlines[4], xlines[8]):
        s0, s1 = max(0, lx - 2), min(w, lx + 3)
        strip = arr[y0:y1, s0:s1]
        if strip.shape[1] >= 2:
            v_hits.append(float((np.max(np.abs(np.diff(strip, axis=1)), axis=2).max(axis=1) > 12).mean()))
    h_hits = []
    for ly in (ylines[0], ylines[4], ylines[8]):
        s0, s1 = max(0, ly - 2), min(h, ly + 3)
        strip = arr[s0:s1, x0:x1]
        if strip.shape[0] >= 2:
            h_hits.append(float((np.max(np.abs(np.diff(strip, axis=0)), axis=2).max(axis=0) > 12).mean()))
    v_ok = float(np.mean(v_hits)) if v_hits else 0.0
    h_ok = float(np.mean(h_hits)) if h_hits else 0.0
    if v_ok < 0.50 or h_ok < 0.50:
        return None

    return {
        "type": btype,
        "score": cached.get("score", 0.0),
        "orientation": orientation,
        "norm": cached["norm"],
        "box_orig": (x0, y0, x1, y1),
        "xlines_norm": list(xlines_norm),
        "ylines_norm": list(ylines_norm),
        "contrast": cached.get("contrast", 0.0),
        "v_cov": round(v_ok, 2),
        "h_cov": round(h_ok, 2),
    }


def _otsu_threshold_1d(values: np.ndarray, lo_clip: float = 90.0, hi_clip: float = 195.0) -> float:
    """Sıralı 1D değerlerde sınıflar arası varyansı maksimize eden tam boşluk-ortası eşiği döndürür."""
    vals = np.sort(np.asarray(values, dtype=np.float32))
    n = int(vals.size)
    if n < 2:
        return 140.0
    if float(vals[-1] - vals[0]) < 25.0:
        return float(max(lo_clip, min(hi_clip, float(vals[0] + vals[-1]) * 0.5)))

    prefix = np.cumsum(vals, dtype=np.float64)
    total = float(prefix[-1])
    best_var = -1.0
    best_thr = float((vals[0] + vals[-1]) * 0.5)
    for k in range(1, n):
        if vals[k] - vals[k - 1] < 1e-4:
            continue
        w0 = float(k)
        w1 = float(n - k)
        m0 = float(prefix[k - 1]) / w0
        m1 = (total - float(prefix[k - 1])) / w1
        var_b = w0 * w1 * (m0 - m1) ** 2
        if var_b > best_var:
            best_var = var_b
            best_thr = float(vals[k - 1] + vals[k]) * 0.5
    return float(max(lo_clip, min(hi_clip, best_thr)))


def classify_board_squares(image: Image.Image, board_info: Dict[str, Any]) -> Dict[str, Any]:
    """Orijinal (etiketsiz) tahta üzerinde 64 kareyi W (beyaz), B (siyah) ve . (boş) olarak sınıflandırır."""
    arr = np.asarray(image.convert("RGB"), dtype=np.float32)
    h, w, _ = arr.shape
    gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    xlines = [int(round(x * w)) for x in board_info["xlines_norm"]]
    ylines = [int(round(y * h)) for y in board_info["ylines_norm"]]
    orient = (board_info.get("orientation") or "white").lower()

    feats = []
    for r in range(8):
        for c in range(8):
            x0, x1 = xlines[c], xlines[c + 1]
            y0, y1 = ylines[r], ylines[r + 1]
            cw, ch = max(4, x1 - x0), max(4, y1 - y0)
            pw, ph = max(2, int(cw * 0.14)), max(2, int(ch * 0.14))
            mx, my = max(1, int(cw * 0.08)), max(1, int(ch * 0.08))
            corners = np.concatenate(
                [
                    arr[y0 + my : y0 + my + ph, x0 + mx : x0 + mx + pw].reshape(-1, 3),
                    arr[y0 + my : y0 + my + ph, x1 - mx - pw : x1 - mx].reshape(-1, 3),
                    arr[y1 - my - ph : y1 - my, x0 + mx : x0 + mx + pw].reshape(-1, 3),
                    arr[y1 - my - ph : y1 - my, x1 - mx - pw : x1 - mx].reshape(-1, 3),
                ],
                axis=0,
            )
            bg_rgb = np.median(corners, axis=0)
            cx0, cx1 = x0 + int(cw * 0.22), x1 - int(cw * 0.22)
            cy0, cy1 = y0 + int(ch * 0.18), y1 - int(ch * 0.16)
            center = arr[cy0:cy1, cx0:cx1]
            cgray = gray[cy0:cy1, cx0:cx1]
            if center.size == 0:
                feats.append((0.0, 0.0, 0.0))
                continue
            dist_from_bg = np.linalg.norm(center - bg_rgb, axis=2)
            fg_mask = dist_from_bg > 22.0
            fg_frac = float(np.mean(fg_mask))
            edge_std = float(np.std(cgray))
            if fg_frac > 0.14:
                # dist > 22 maskesinin üst çeyreği hem açık karedeki beyaz taşların
                # gövdesini korur hem de koyu taşların arka plan sızıntısını önler
                fg_luma = cgray[fg_mask]
                fg_p75 = float(np.percentile(fg_luma, 75))
            else:
                fg_p75 = 0.0
            feats.append((fg_frac, edge_std, fg_p75))

    occ = [f for f in feats if f[0] > 0.20 and f[1] > 18.0]
    if occ:
        lumas = np.array([f[2] for f in occ], dtype=np.float32)
        split = _otsu_threshold_1d(lumas, lo_clip=95.0, hi_clip=195.0)
    else:
        split = 145.0

    square_map: Dict[str, str] = {}
    rows_txt: List[str] = []
    files = "hgfedcba" if orient == "black" else "abcdefgh"
    for r in range(8):
        rank = (r + 1) if orient == "black" else (8 - r)
        row_syms: List[str] = []
        for c in range(8):
            fg_frac, edge_std, fg_p75 = feats[r * 8 + c]
            if fg_frac > 0.20 and edge_std > 18.0:
                sym = "W" if fg_p75 >= split else "B"
            else:
                sym = "."
            row_syms.append(sym)
            square_map[f"{files[c]}{rank}"] = sym
        rows_txt.append(f"{rank}: " + " ".join(row_syms))
    rows_txt.append("   " + " ".join(files))

    return {
        "square_map": square_map,
        "board_ascii": "\n".join(rows_txt),
        "occupied_count": len(occ),
    }


def square_to_norm(
    board_info: Dict[str, Any], square: str, orientation: Optional[str] = None
) -> Tuple[float, float]:
    """'e2', 'f1', 'c4' gibi satranç karesini 0..1000 normalize merkez koordinatına çevirir."""
    sq = square.strip().lower()
    if len(sq) != 2 or sq[0] not in "abcdefgh" or sq[1] not in "12345678":
        raise ValueError(f"Geçersiz tahta karesi: {square!r}")
    orient = (orientation or board_info.get("orientation") or "white").lower()
    file_idx = ord(sq[0]) - ord("a")  # 0..7
    rank_num = int(sq[1])  # 1..8

    if orient == "black":
        col = 7 - file_idx
        row = rank_num - 1
    else:
        col = file_idx
        row = 8 - rank_num

    xlines = board_info.get("xlines_norm")
    ylines = board_info.get("ylines_norm")
    if xlines and ylines and len(xlines) == 9 and len(ylines) == 9:
        cx = (xlines[col] + xlines[col + 1]) * 0.5
        cy = (ylines[row] + ylines[row + 1]) * 0.5
    else:
        nx0, ny0, nx1, ny1 = board_info["norm"]
        cx = nx0 + ((col + 0.5) / 8.0) * (nx1 - nx0)
        cy = ny0 + ((row + 0.5) / 8.0) * (ny1 - ny0)

    return (max(0.0, min(1000.0, cx * 1000.0)), max(0.0, min(1000.0, cy * 1000.0)))


def annotate_board(
    image: Image.Image, board_info: Dict[str, Any], out_path: str = LATEST_BOARD_PATH
) -> str:
    """Tahtayı yüksek çözünürlükte kırpar ve a..h / 1..8 kare etiketleri çizer."""
    ensure_dirs()
    w, h = image.size
    x0, y0, x1, y1 = board_info["box_orig"]
    bw = max(1, x1 - x0)
    bh = max(1, y1 - y0)
    pad_x = max(24, int(bw * 0.06))
    pad_y = max(24, int(bh * 0.06))

    cx0 = max(0, x0 - pad_x)
    cy0 = max(0, y0 - pad_y)
    cx1 = min(w, x1 + pad_x)
    cy1 = min(h, y1 + pad_y)
    crop = image.crop((cx0, cy0, cx1, cy1)).convert("RGBA")

    cw, ch = crop.size
    scale = 1.0
    if max(cw, ch) < 760:
        scale = 760.0 / max(1, max(cw, ch))
    elif max(cw, ch) > 960:
        scale = 960.0 / max(1, max(cw, ch))
    if scale != 1.0:
        crop = crop.resize((int(cw * scale), int(ch * scale)), Image.Resampling.LANCZOS)

    overlay = Image.new("RGBA", crop.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    xlines_px = [int(round((lx * w - cx0) * scale)) for lx in board_info["xlines_norm"]]
    ylines_px = [int(round((ly * h - cy0) * scale)) for ly in board_info["ylines_norm"]]
    bx0, bx1 = xlines_px[0], xlines_px[-1]
    by0, by1 = ylines_px[0], ylines_px[-1]

    for lx in xlines_px:
        draw.line([(lx, by0), (lx, by1)], fill=(0, 230, 255, 130), width=1)
    for ly in ylines_px:
        draw.line([(bx0, ly), (bx1, ly)], fill=(0, 230, 255, 130), width=1)
    draw.rectangle([(bx0, by0), (bx1, by1)], outline=(0, 230, 255, 220), width=2)

    orient = (board_info.get("orientation") or "white").lower()
    files = "hgfedcba" if orient == "black" else "abcdefgh"
    ranks = [str(r + 1) for r in range(8)] if orient == "black" else [str(8 - r) for r in range(8)]

    for c in range(8):
        tx = (xlines_px[c] + xlines_px[c + 1]) // 2
        label = files[c]
        draw.rectangle([(tx - 8, max(0, by0 - 18)), (tx + 8, max(16, by0 - 2))], fill=(0, 0, 0, 190))
        draw.text((tx - 3, max(1, by0 - 16)), label, fill=(255, 255, 100, 255))
        by_bot = min(crop.height - 17, by1 + 2)
        draw.rectangle([(tx - 8, by_bot), (tx + 8, by_bot + 16)], fill=(0, 0, 0, 190))
        draw.text((tx - 3, by_bot + 2), label, fill=(255, 255, 100, 255))

    for r in range(8):
        ty = (ylines_px[r] + ylines_px[r + 1]) // 2
        label = ranks[r]
        lx_left = max(0, bx0 - 18)
        draw.rectangle([(lx_left, ty - 8), (lx_left + 16, ty + 8)], fill=(0, 0, 0, 190))
        draw.text((lx_left + 5, ty - 6), label, fill=(255, 255, 100, 255))
        lx_right = min(crop.width - 17, bx1 + 2)
        draw.rectangle([(lx_right, ty - 8), (lx_right + 16, ty + 8)], fill=(0, 0, 0, 190))
        draw.text((lx_right + 5, ty - 6), label, fill=(255, 255, 100, 255))

    combined = Image.alpha_composite(crop, overlay).convert("RGB")
    combined.save(out_path, format="JPEG", quality=90)
    return out_path


def compute_image_signature(image: Image.Image) -> np.ndarray:
    """Değişim/takılma algılamak için hızlı 64x64 gri görüntü imzası döndürür."""
    small = image.convert("L").resize((64, 64), Image.Resampling.BILINEAR)
    return np.asarray(small, dtype=np.float32)


def _decode_prop(val: Any) -> str:
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="ignore").strip("\x00")
    if isinstance(val, str):
        return val.strip("\x00")
    return ""


def _get_window_title(dpy: display.Display, win: Any) -> str:
    net_wm_name = dpy.intern_atom("_NET_WM_NAME")
    utf8_string = dpy.intern_atom("UTF8_STRING")
    try:
        prop = win.get_full_property(net_wm_name, utf8_string)
        if prop and prop.value:
            title = _decode_prop(prop.value)
            if title:
                return title
    except Exception:
        pass
    try:
        name = win.get_wm_name()
        if name:
            return str(name)
    except Exception:
        pass
    return "Google Chrome"


def get_active_window_info() -> Tuple[Optional[int], str]:
    """X11 üzerinde şu an odakta olan pencerenin ID ve başlığını döndürür."""
    dpy = display.Display()
    try:
        root = dpy.screen().root
        atom = dpy.intern_atom("_NET_ACTIVE_WINDOW")
        prop = root.get_full_property(atom, X.AnyPropertyType)
        if not prop or not prop.value:
            return None, ""
        wid = int(prop.value[0])
        if wid <= 0:
            return None, ""
        win = dpy.create_resource_object("window", wid)
        return wid, _get_window_title(dpy, win)
    except Exception:
        return None, ""
    finally:
        dpy.close()


def _get_x11_chrome_windows() -> List[ChromeTarget]:
    """X11 masaüstünde açık ve görünür Google Chrome pencerelerini bulur."""
    targets: List[ChromeTarget] = []
    dpy = display.Display()
    try:
        root = dpy.screen().root
        screen_w = dpy.screen().width_in_pixels
        screen_h = dpy.screen().height_in_pixels
        client_list_atom = dpy.intern_atom("_NET_CLIENT_LIST")
        prop = root.get_full_property(client_list_atom, X.AnyPropertyType)
        win_ids = list(prop.value) if prop and prop.value else [c.id for c in root.query_tree().children]

        seen = set()
        for wid in win_ids:
            if wid in seen:
                continue
            seen.add(wid)
            try:
                win = dpy.create_resource_object("window", int(wid))
                wm_class = win.get_wm_class() or ("", "")
                class_joined = " ".join(str(x).lower() for x in wm_class)
                title = _get_window_title(dpy, win)
                is_chrome = (
                    "google-chrome" in class_joined
                    or "chromium" in class_joined
                    or "google chrome" in title.lower()
                )
                if not is_chrome:
                    continue

                attrs = win.get_attributes()
                if attrs.map_state != X.IsViewable:
                    continue
                geom = win.get_geometry()
                if geom.width < 200 or geom.height < 200:
                    continue

                abs_coords = root.translate_coords(win, 0, 0)
                left = max(0, int(abs_coords.x))
                top = max(0, int(abs_coords.y))
                right = min(screen_w, int(abs_coords.x + geom.width))
                bottom = min(screen_h, int(abs_coords.y + geom.height))
                width = right - left
                height = bottom - top
                if width < 100 or height < 100:
                    continue

                targets.append(
                    ChromeTarget(
                        source="x11",
                        target_id=str(wid),
                        title=title,
                        window_id=int(wid),
                        rect={"left": left, "top": top, "width": width, "height": height},
                    )
                )
            except Exception:
                continue
    finally:
        dpy.close()
    return targets


def _get_cdp_tabs(cdp_url: str) -> List[ChromeTarget]:
    """Chrome Remote Debugging (9222) açık ise sekmeleri listeler."""
    targets: List[ChromeTarget] = []
    try:
        resp = requests.get(f"{cdp_url.rstrip('/')}/json", timeout=1.0)
        if resp.status_code != 200:
            return targets
        items = resp.json()
        for item in items:
            if item.get("type") != "page":
                continue
            ws_url = item.get("webSocketDebuggerUrl") or ""
            url = item.get("url") or ""
            if not ws_url or url.startswith("devtools://"):
                continue
            targets.append(
                ChromeTarget(
                    source="cdp",
                    target_id=str(item.get("id", ws_url)),
                    title=item.get("title") or url or "Chrome Sekmesi",
                    url=url,
                    ws_url=ws_url,
                )
            )
    except Exception:
        pass
    return targets


def list_targets(cdp_url: str = "http://127.0.0.1:9222") -> List[ChromeTarget]:
    """Önce CDP sekmelerini, ardından açık X11 Chrome pencerelerini listeler."""
    targets = _get_cdp_tabs(cdp_url)
    targets.extend(_get_x11_chrome_windows())
    return targets


def annotate_grid(
    image: Image.Image,
    out_path: str = LATEST_GRID_PATH,
    max_width: int = 0,
    quality: int = 82,
) -> str:
    """Görüntünün kopyası üzerine 0..1000 normalize koordinat kılavuzu çizer."""
    ensure_dirs()
    base = image
    if max_width > 0 and base.width > max_width:
        ratio = max_width / float(base.width)
        base = base.resize((max_width, max(1, int(base.height * ratio))), Image.Resampling.BILINEAR)
    grid_img = base.copy().convert("RGBA")
    overlay = Image.new("RGBA", grid_img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    w, h = grid_img.size

    for step in range(100, 1000, 100):
        x = int(w * step / 1000.0)
        y = int(h * step / 1000.0)
        color = (0, 220, 255, 110) if step == 500 else (255, 255, 0, 75)
        draw.line([(x, 0), (x, h)], fill=color, width=1)
        draw.line([(0, y), (w, y)], fill=color, width=1)

        draw.rectangle([(x + 2, 2), (x + 32, 16)], fill=(0, 0, 0, 175))
        draw.text((x + 4, 3), str(step), fill=(255, 255, 120, 240))
        draw.rectangle([(2, y + 2), (32, y + 16)], fill=(0, 0, 0, 175))
        draw.text((4, y + 3), str(step), fill=(255, 255, 120, 240))

    combined = Image.alpha_composite(grid_img, overlay).convert("RGB")
    combined.save(out_path, format="JPEG", quality=quality)
    return out_path


class ChromeBridge:
    """Seçilen hedef Chrome sekmesi veya X11 penceresi üzerinde hızlı yakalama ve kontrol sağlar."""

    def __init__(self) -> None:
        self._cdp_sessions: Dict[str, CDPSession] = {}
        self._dpy: Optional[display.Display] = None
        self._sct: Optional[Any] = None
        self._cached_board_info: Optional[Dict[str, Any]] = None
        self._cached_board_target_id: Optional[str] = None

    def _get_dpy(self) -> display.Display:
        if self._dpy is None:
            self._dpy = display.Display()
        return self._dpy

    def _reset_dpy(self) -> None:
        if self._dpy is not None:
            try:
                self._dpy.close()
            except Exception:
                pass
            self._dpy = None

    def _get_sct(self) -> Any:
        if self._sct is None:
            self._sct = mss.mss()
        return self._sct

    def _reset_sct(self) -> None:
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None

    def close(self) -> None:
        for sess in self._cdp_sessions.values():
            sess.close()
        self._cdp_sessions.clear()
        self._reset_dpy()
        self._reset_sct()

    def _get_cdp_session(self, target: ChromeTarget) -> CDPSession:
        sess = self._cdp_sessions.get(target.ws_url)
        if sess is None:
            sess = CDPSession(target.ws_url)
            self._cdp_sessions[target.ws_url] = sess
        return sess

    def _get_active_wid_and_title(self, dpy: display.Display) -> Tuple[Optional[int], str]:
        try:
            root = dpy.screen().root
            atom = dpy.intern_atom("_NET_ACTIVE_WINDOW")
            prop = root.get_full_property(atom, X.AnyPropertyType)
            if not prop or not prop.value:
                return None, ""
            wid = int(prop.value[0])
            if wid <= 0:
                return None, ""
            win = dpy.create_resource_object("window", wid)
            return wid, _get_window_title(dpy, win)
        except Exception:
            return None, ""

    def _get_x11_rect_fast(self, dpy: display.Display, target: ChromeTarget) -> Dict[str, int]:
        if target.window_id is None:
            if target.rect:
                return target.rect
            raise RuntimeError("X11 pencere kimliği eksik.")
        try:
            root = dpy.screen().root
            win = dpy.create_resource_object("window", target.window_id)
            attrs = win.get_attributes()
            if attrs.map_state == X.IsViewable:
                geom = win.get_geometry()
                if geom.width >= 100 and geom.height >= 100:
                    abs_coords = root.translate_coords(win, 0, 0)
                    screen_w = dpy.screen().width_in_pixels
                    screen_h = dpy.screen().height_in_pixels
                    left = max(0, int(abs_coords.x))
                    top = max(0, int(abs_coords.y))
                    right = min(screen_w, int(abs_coords.x + geom.width))
                    bottom = min(screen_h, int(abs_coords.y + geom.height))
                    if right - left >= 100 and bottom - top >= 100:
                        target.rect = {
                            "left": left,
                            "top": top,
                            "width": right - left,
                            "height": bottom - top,
                        }
                        return target.rect
        except Exception:
            pass
        return self._refresh_x11_rect(target)

    def _refresh_x11_rect(self, target: ChromeTarget) -> Dict[str, int]:
        if target.window_id is None:
            if target.rect:
                return target.rect
            raise RuntimeError("X11 pencere kimliği eksik.")
        for win_target in _get_x11_chrome_windows():
            if win_target.window_id == target.window_id and win_target.rect:
                target.rect = win_target.rect
                target.title = win_target.title
                return win_target.rect
        if target.rect:
            return target.rect
        raise RuntimeError("Seçili Chrome penceresi artık görünür değil veya kapatılmış.")

    def focus_target(self, target: ChromeTarget) -> bool:
        """X11 Chrome penceresini öne getirir."""
        if target.source != "x11" or target.window_id is None:
            return True
        try:
            dpy = self._get_dpy()
            self._focus_x11_window(dpy, target.window_id)
            return True
        except Exception:
            self._reset_dpy()
            try:
                dpy = self._get_dpy()
                self._focus_x11_window(dpy, target.window_id)
                return True
            except Exception:
                return False

    def capture(self, target: ChromeTarget, draw_grid: bool = True, save_files: bool = True) -> Dict[str, Any]:
        """Hedef Chrome sekmesinin ekran görüntüsünü, tahta algısını ve odak bilgisini hızlı yakalar."""
        ensure_dirs()
        console_errors: List[str] = []
        is_target_focused = True
        active_title = target.title

        if target.source == "cdp":
            try:
                sess = self._get_cdp_session(target)
                img = sess.capture_image()
                console_errors = sess.pop_errors()
            except Exception:
                self._cdp_sessions.pop(target.ws_url, None)
                sess = self._get_cdp_session(target)
                img = sess.capture_image()
                console_errors = sess.pop_errors()
        else:
            try:
                dpy = self._get_dpy()
                rect = self._get_x11_rect_fast(dpy, target)
                active_wid, active_title = self._get_active_wid_and_title(dpy)
            except Exception:
                self._reset_dpy()
                dpy = self._get_dpy()
                rect = self._get_x11_rect_fast(dpy, target)
                active_wid, active_title = self._get_active_wid_and_title(dpy)
            is_target_focused = active_wid == target.window_id
            try:
                raw = self._get_sct().grab(rect)
            except Exception:
                self._reset_sct()
                raw = self._get_sct().grab(rect)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

        # 4K ekranlarda hızlı ölçekleme (BILINEAR, LANCZOS'tan ~5x hızlı)
        if img.width > 1600:
            ratio = 1600.0 / img.width
            img = img.resize((1600, max(1, int(img.height * ratio))), Image.Resampling.BILINEAR)

        # Önbelleklenmiş tahta ızgarasını önce ~2 ms içinde doğrula
        board_info: Optional[Dict[str, Any]] = None
        if self._cached_board_info is not None and self._cached_board_target_id == target.target_id:
            board_info = _verify_cached_board(img, self._cached_board_info)
        if board_info is None:
            board_info = detect_board_8x8(img)
            self._cached_board_info = board_info
            self._cached_board_target_id = target.target_id if board_info is not None else None

        board_image_path: Optional[str] = None
        board_sig: Optional[np.ndarray] = None
        if board_info:
            sq_info = classify_board_squares(img, board_info)
            board_info.update(sq_info)
            if save_files:
                board_image_path = annotate_board(img, board_info, LATEST_BOARD_PATH)
            x0, y0, x1, y1 = board_info["box_orig"]
            board_sig = compute_image_signature(img.crop((x0, y0, x1, y1)))

        if save_files:
            # Tahta ayrıca yüksek çözünürlüklü 2. görsel olarak eklendiğinde genel kareyi daha kompakt gönder
            ctx_max = 1024 if board_info else 1280
            ctx_q = 78 if board_info else 82
            img.save(LATEST_SCREEN_PATH, format="JPEG", quality=82)
            if draw_grid:
                grid_path = annotate_grid(img, LATEST_GRID_PATH, max_width=ctx_max, quality=ctx_q)
            else:
                if img.width > ctx_max:
                    ratio = ctx_max / float(img.width)
                    compact = img.resize((ctx_max, max(1, int(img.height * ratio))), Image.Resampling.BILINEAR)
                    compact.save(LATEST_GRID_PATH, format="JPEG", quality=ctx_q)
                    grid_path = LATEST_GRID_PATH
                else:
                    grid_path = LATEST_SCREEN_PATH
        else:
            grid_path = LATEST_GRID_PATH if draw_grid else LATEST_SCREEN_PATH

        frame_sig = compute_image_signature(img)

        return {
            "screen_path": LATEST_SCREEN_PATH,
            "model_image_path": grid_path,
            "board_image_path": board_image_path,
            "board_info": board_info,
            "console_errors": console_errors,
            "width": img.width,
            "height": img.height,
            "is_target_focused": is_target_focused,
            "active_window_title": active_title,
            "frame_sig": frame_sig,
            "board_sig": board_sig,
        }

    def _check_failsafe(self, dpy: display.Display) -> None:
        ptr = dpy.screen().root.query_pointer()
        if ptr.root_x < 10 and ptr.root_y < 10:
            raise FailSafeError("Acil Durdurma tetiklendi: Fare sol üst köşeye çekildi.")

    def _focus_x11_window(self, dpy: display.Display, window_id: int) -> None:
        active_wid, _ = self._get_active_wid_and_title(dpy)
        if active_wid == window_id:
            return
        root = dpy.screen().root
        net_active = dpy.intern_atom("_NET_ACTIVE_WINDOW")
        win = dpy.create_resource_object("window", window_id)
        ev = xevent.ClientMessage(
            window=win,
            client_type=net_active,
            data=(32, [1, X.CurrentTime, 0, 0, 0]),
        )
        root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        dpy.flush()
        time.sleep(0.05)

    def _norm_to_screen(
        self,
        target: ChromeTarget,
        nx: float,
        ny: float,
        rect: Optional[Dict[str, int]] = None,
    ) -> Tuple[int, int]:
        r = rect if rect is not None else self._get_x11_rect_fast(self._get_dpy(), target)
        sx = r["left"] + int(round((max(0.0, min(1000.0, nx)) / 1000.0) * r["width"]))
        sy = r["top"] + int(round((max(0.0, min(1000.0, ny)) / 1000.0) * r["height"]))
        return sx, sy

    def execute_action(
        self,
        target: ChromeTarget,
        action: Dict[str, Any],
        board_info: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Modelin veya motorun önerdiği aksiyonu hızlı ve güvenli biçimde uygular."""
        act_type = str(action.get("type", "none")).lower()
        if act_type in ("none", "done", ""):
            return "Aksiyon yok (izleme)."
        if act_type == "wait":
            secs = max(0.1, min(10.0, float(action.get("seconds", 1.0))))
            time.sleep(secs)
            return f"{secs:.1f} sn beklendi."

        nx = float(action.get("x", 500))
        ny = float(action.get("y", 500))
        nx2 = float(action.get("x2", 500))
        ny2 = float(action.get("y2", 500))

        # board_move: 8x8 tahta karesi adını 0 piksel hatayla hızlı 2-tıkla hamleye çevir
        if act_type == "board_move":
            from_sq = str(action.get("from_square") or "").strip().lower()
            to_sq = str(action.get("to_square") or "").strip().lower()
            promotion = str(action.get("promotion") or "").strip().lower()
            orient = action.get("orientation") or (board_info.get("orientation") if board_info else "white")
            if not board_info:
                return "Tahta algılanamadığı için board_move atlandı."
            try:
                fx, fy = square_to_norm(board_info, from_sq, orient)
                tx, ty = square_to_norm(board_info, to_sq, orient)
            except ValueError as exc:
                return f"Geçersiz board_move karesi: {exc}"

            sq_map = board_info.get("square_map") or {}
            if sq_map:
                my_sym = "W" if orient == "white" else "B"
                enemy_sym = "B" if my_sym == "W" else "W"
                src_state = sq_map.get(from_sq, "?")
                dst_state = sq_map.get(to_sq, "?")
                if src_state == ".":
                    return f"ENGELLENDİ: {from_sq} karesi BOŞ; {from_sq}->{to_sq} tıklanmadı."
                if src_state == enemy_sym:
                    return f"ENGELLENDİ: {from_sq} karesinde RAKİP taşı ({enemy_sym}) var, kendi taşın ({my_sym}) değil!"
                if dst_state == my_sym:
                    return f"ENGELLENDİ: {to_sq} karesinde zaten kendi taşın ({my_sym}) var!"

            use_drag = bool(action.get("use_drag", False))
            if target.source == "cdp":
                sess = self._get_cdp_session(target)
                if use_drag:
                    sess.drag(fx, fy, tx, ty, duration=0.14)
                else:
                    sess.click(fx, fy, clicks=1)
                    time.sleep(0.075)
                    sess.click(tx, ty, clicks=1)
                if promotion:
                    # Standart web satranç UI'larında vezir terfisi hedef karede ilk sırada açılır
                    time.sleep(0.09)
                    sess.click(tx, ty, clicks=1)
                mode_lbl = "drag" if use_drag else "2-tık"
                return f"CDP tahta hamlesi ({mode_lbl}): {from_sq} -> {to_sq}{promotion} ({orient})"

            def _do_x11_board_move() -> str:
                dpy = self._get_dpy()
                self._check_failsafe(dpy)
                if target.window_id is not None:
                    self._focus_x11_window(dpy, target.window_id)
                rect = self._get_x11_rect_fast(dpy, target)
                sx1, sy1 = self._norm_to_screen(target, fx, fy, rect=rect)
                sx2, sy2 = self._norm_to_screen(target, tx, ty, rect=rect)
                if use_drag:
                    self._x11_drag(dpy, sx1, sy1, sx2, sy2, duration=0.15)
                else:
                    self._x11_click(dpy, sx1, sy1, clicks=1)
                    time.sleep(0.085)
                    self._x11_click(dpy, sx2, sy2, clicks=1)
                if promotion:
                    time.sleep(0.10)
                    self._x11_click(dpy, sx2, sy2, clicks=1)
                mode_lbl = "drag" if use_drag else "2-tık"
                return f"X11 tahta hamlesi ({mode_lbl}): {from_sq} -> {to_sq}{promotion} px({sx1},{sy1})->({sx2},{sy2})"

            try:
                return _do_x11_board_move()
            except FailSafeError:
                raise
            except Exception:
                self._reset_dpy()
                return _do_x11_board_move()

        if target.source == "cdp":
            sess = self._get_cdp_session(target)
            if act_type == "click":
                sess.click(nx, ny, clicks=1)
                return f"CDP tıklandı ({int(nx)}, {int(ny)})."
            if act_type == "double_click":
                sess.click(nx, ny, clicks=2)
                return f"CDP çift tıklandı ({int(nx)}, {int(ny)})."
            if act_type == "drag":
                sess.drag(nx, ny, nx2, ny2)
                return f"CDP sürüklendi ({int(nx)},{int(ny)}) -> ({int(nx2)},{int(ny2)})."
            if act_type == "key":
                key_name = str(action.get("key") or "Space")
                sess.press_key(key_name)
                return f"CDP tuşa basıldı: {key_name}."
            if act_type == "type":
                txt = str(action.get("text") or "")
                sess.type_text(txt)
                return f"CDP metin yazıldı ({len(txt)} krk)."
            return f"Bilinmeyen CDP aksiyonu: {act_type}"

        # Mod B: X11 XTest kontrolü (tek Display bağlantısı, düşük gecikme)
        dpy = self._get_dpy()
        self._check_failsafe(dpy)
        if target.window_id is not None:
            self._focus_x11_window(dpy, target.window_id)
        rect = self._get_x11_rect_fast(dpy, target)

        if act_type in ("click", "double_click"):
            sx, sy = self._norm_to_screen(target, nx, ny, rect=rect)
            clicks = 2 if act_type == "double_click" else 1
            self._x11_click(dpy, sx, sy, clicks=clicks)
            return f"X11 tıklandı ({int(nx)},{int(ny)}) -> px({sx},{sy})."

        if act_type == "drag":
            sx1, sy1 = self._norm_to_screen(target, nx, ny, rect=rect)
            sx2, sy2 = self._norm_to_screen(target, nx2, ny2, rect=rect)
            self._x11_drag(dpy, sx1, sy1, sx2, sy2)
            return f"X11 sürüklendi ({int(nx)},{int(ny)})->({int(nx2)},{int(ny2)})."

        if act_type == "key":
            key_name = str(action.get("key") or "space")
            self._x11_press_key(dpy, key_name)
            return f"X11 tuşa basıldı: {key_name}."

        if act_type == "type":
            txt = str(action.get("text") or "")
            self._x11_type_text(dpy, txt)
            return f"X11 metin yazıldı ({len(txt)} krk)."
        return f"Bilinmeyen X11 aksiyonu: {act_type}"

    def _x11_move(self, dpy: display.Display, sx: int, sy: int) -> None:
        self._check_failsafe(dpy)
        xtest.fake_input(dpy, X.MotionNotify, x=sx, y=sy)
        dpy.sync()

    def _x11_click(self, dpy: display.Display, sx: int, sy: int, clicks: int = 1) -> None:
        self._x11_move(dpy, sx, sy)
        time.sleep(0.018)
        for i in range(clicks):
            self._check_failsafe(dpy)
            xtest.fake_input(dpy, X.ButtonPress, 1)
            dpy.sync()
            time.sleep(0.030)
            xtest.fake_input(dpy, X.ButtonRelease, 1)
            dpy.sync()
            if i + 1 < clicks:
                time.sleep(0.030)

    def _x11_drag(
        self, dpy: display.Display, sx1: int, sy1: int, sx2: int, sy2: int, duration: float = 0.16
    ) -> None:
        self._x11_move(dpy, sx1, sy1)
        time.sleep(0.02)
        xtest.fake_input(dpy, X.ButtonPress, 1)
        dpy.sync()
        try:
            time.sleep(0.025)
            steps = 10
            step_sleep = max(0.008, duration / steps)
            for i in range(1, steps + 1):
                t = i / steps
                cx = int(round(sx1 + (sx2 - sx1) * t))
                cy = int(round(sy1 + (sy2 - sy1) * t))
                self._x11_move(dpy, cx, cy)
                time.sleep(step_sleep)
            time.sleep(0.02)
        finally:
            # FailSafeError veya başka hata çıksa dahi sol fare tuşu asla basılı kalmasın!
            try:
                xtest.fake_input(dpy, X.ButtonRelease, 1)
                dpy.sync()
            except Exception:
                pass

    def _x11_press_key(self, dpy: display.Display, key_name: str) -> None:
        self._check_failsafe(dpy)
        key_aliases = {
            "enter": "Return",
            "return": "Return",
            "space": "space",
            " ": "space",
            "escape": "Escape",
            "esc": "Escape",
            "tab": "Tab",
            "backspace": "BackSpace",
            "up": "Up",
            "down": "Down",
            "left": "Left",
            "right": "Right",
            "arrowup": "Up",
            "arrowdown": "Down",
            "arrowleft": "Left",
            "arrowright": "Right",
        }
        xk_name = key_aliases.get(key_name.lower(), key_name)
        keysym = XK.string_to_keysym(xk_name)
        if not keysym and len(key_name) == 1:
            keysym = XK.string_to_keysym(key_name)
        if not keysym:
            raise RuntimeError(f"Desteklenmeyen tuş adı: {key_name}")
        keycode = dpy.keysym_to_keycode(keysym)
        if not keycode:
            raise RuntimeError(f"Tuş kodu bulunamadı: {key_name}")

        need_shift = len(key_name) == 1 and key_name.isupper()
        shift_code = dpy.keysym_to_keycode(XK.XK_Shift_L)
        if need_shift and shift_code:
            xtest.fake_input(dpy, X.KeyPress, shift_code)
        xtest.fake_input(dpy, X.KeyPress, keycode)
        dpy.sync()
        time.sleep(0.018)
        xtest.fake_input(dpy, X.KeyRelease, keycode)
        if need_shift and shift_code:
            xtest.fake_input(dpy, X.KeyRelease, shift_code)
        dpy.sync()

    def _x11_type_text(self, dpy: display.Display, text: str) -> None:
        for ch in text:
            if ch == " ":
                self._x11_press_key(dpy, "space")
            elif ch == "\n":
                self._x11_press_key(dpy, "Return")
            else:
                try:
                    self._x11_press_key(dpy, ch)
                except RuntimeError:
                    continue
            time.sleep(0.006)
