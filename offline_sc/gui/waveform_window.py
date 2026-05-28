"""Snuffler-style waveform browser using QPainter (no matplotlib).

Mouse
  Scroll wheel          zoom in / out at cursor (continuous, trackpad-friendly)
  Horizontal swipe      pan (trackpad two-finger)
  Left drag             pan
  Ruler drag            rubber-band zoom to selected time window (no modifier)
  Ctrl + left drag      rubber-band zoom (alternate, in trace area)
  Double-click          zoom in 2× anchored at cursor
  Right-click           zoom out 2× anchored at cursor

Keyboard
  ← / →          pan left / right  (35 % of span)
  ↑ / ↓          scroll channels up / down one slot
  Page Up/Down   scroll one full page of channels
  + / =          zoom in   (÷ 1.6)
  −              zoom out  (× 1.6)
  f              fit full archive
  Space          advance one window width
  b              go back one window width
  r              reload current view
  z              toggle Z-only / all components
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Optional

import numpy as np
from PyQt5.QtCore import (
    Qt, QPointF, QRect, QThread, QTimer,
    pyqtSignal, pyqtSlot,
)
from PyQt5.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF,
)
from PyQt5.QtWidgets import (
    QAction, QHBoxLayout, QLabel, QMainWindow, QScrollBar,
    QSizePolicy, QStatusBar, QToolBar, QVBoxLayout, QWidget,
)
from obspy import UTCDateTime

from offline_sc.core.archive import ArchiveIndex, ChannelInfo, get_waveforms

# ── layout ───────────────────────────────────────────────────────────────────
TRACK_H  = 80     # px per trace slot
LABEL_W  = 148    # left label panel width
RULER_H  = 46     # bottom time ruler height
MINI_H   = 64     # minimap strip height
MAX_PTS  = 4000   # max pts per trace (decimated to screen)
MINI_PTS = 600    # pts per channel in minimap RMS
MIN_SPAN   = 2.0    # minimum zoom window (seconds)
ZOOM_F     = 1.6    # factor per toolbar / keyboard zoom step
ZOOM_WHEEL = 1.5    # factor per scroll-wheel tick (1 notch = 50% zoom)
PAN_F      = 0.35   # fraction of span per pan keystroke
DEBOUNCE   = 180    # ms debounce before data reload

# ── colours ──────────────────────────────────────────────────────────────────
C_BG        = QColor("#ffffff")
C_BG_ALT    = QColor("#f4f4f4")
C_BG_LABEL  = QColor("#e8e8e8")
C_DIVIDER   = QColor("#cccccc")
C_ZERO      = QColor("#dddddd")
C_GRID      = QColor("#eeeeee")
C_RULER_BG  = QColor("#f0f0f0")
C_RULER_FG  = QColor("#666666")
C_RULER_TK  = QColor("#aaaaaa")
C_NO_DATA   = QColor("#aaaaaa")
C_LOADING   = QColor("#999999")
C_MINI_BG   = QColor("#f0f0f0")
C_MINI_FILL = QColor(30, 100, 200, 40)
C_MINI_EDGE = QColor("#336699")

C_TRACE = QColor("#222222")   # all trace lines drawn in this color


def _clr(i: int) -> QColor:
    return C_TRACE


# ── tick interval helpers ─────────────────────────────────────────────────────

_TICK_CANDIDATES = [
    0.001, 0.002, 0.005,
    0.01, 0.02, 0.05,
    0.1, 0.2, 0.5,
    1, 2, 5, 10, 15, 20, 30,
    60, 120, 300, 600, 900, 1800,
    3600, 7200, 21600, 43200, 86400,
]


def _nice_interval(span: float, width_px: int, min_px: int = 60) -> float:
    for c in _TICK_CANDIDATES:
        if span > 0 and width_px / (span / c) >= min_px:
            return c
    return _TICK_CANDIDATES[-1]


def _fmt_tick(t: float, interval: float) -> str:
    dt = datetime.fromtimestamp(t, tz=timezone.utc)
    if interval < 1.0:
        return dt.strftime("%H:%M:%S.") + f"{dt.microsecond // 1000:03d}"
    if interval < 60:
        return dt.strftime("%H:%M:%S")
    if interval < 3600:
        return dt.strftime("%H:%M")
    if interval < 86400:
        return dt.strftime("%m-%d %H:%M")
    return dt.strftime("%Y-%m-%d")


def _fmt_span(s: float) -> str:
    if s >= 86400:  return f"{s / 86400:.2g} d"
    if s >= 3600:   return f"{s / 3600:.2g} h"
    if s >= 60:     return f"{s / 60:.1f} min"
    return f"{s:.1f} s"


# ── QPainter helper ───────────────────────────────────────────────────────────

def _make_poly(x_arr: np.ndarray, y_arr: np.ndarray) -> QPolygonF:
    return QPolygonF([QPointF(float(x_arr[i]), float(y_arr[i]))
                      for i in range(len(x_arr))])


# ── background workers ────────────────────────────────────────────────────────

class _DataLoader(QThread):
    data_ready = pyqtSignal(dict)   # {seed_id: (t_arr, data_arr)}

    def __init__(self, cfg, channels, t0: float, t1: float, max_pts: int = MAX_PTS):
        super().__init__()
        self.cfg, self.channels = cfg, channels
        self.t0, self.t1, self.max_pts = t0, t1, max_pts

    def run(self):
        result: dict = {}
        ut0, ut1 = UTCDateTime(self.t0), UTCDateTime(self.t1)
        for ch in self.channels:
            try:
                st = get_waveforms(self.cfg, ch, ut0, ut1)
                if not st:
                    continue
                tr = st.merge(method=1)[0]
                tr.detrend("demean")   # remove DC offset before display
                raw = tr.data.astype(float)
                n   = len(raw)
                t0s = tr.stats.starttime.timestamp
                t1s = tr.stats.endtime.timestamp

                # Min-max decimation: for every display-pixel bucket keep both
                # the minimum and maximum sample so that peaks in both
                # directions are preserved — stride decimation aliases badly.
                n_buckets = min(self.max_pts // 2, n)
                step      = max(1, n // n_buckets)
                if step <= 1:
                    data = raw
                    tarr = np.linspace(t0s, t1s, n)
                else:
                    nb    = n // step
                    chunk = raw[: nb * step].reshape(nb, step)
                    mins  = chunk.min(axis=1)
                    maxs  = chunk.max(axis=1)
                    # Interleave min/max; polyline draws vertical segment per bucket
                    data        = np.empty(nb * 2, dtype=float)
                    data[0::2]  = mins
                    data[1::2]  = maxs
                    t_bkt = np.linspace(t0s, t1s, nb)
                    tarr  = np.repeat(t_bkt, 2)

                result[ch.seed_id] = (tarr, data)
            except Exception:
                pass
        self.data_ready.emit(result)


class _MinimapLoader(QThread):
    data_ready = pyqtSignal(dict)   # {seed_id: (t_arr, rms_arr 0..1)}

    def __init__(self, cfg, channels, t_min: float, t_max: float, pts: int = MINI_PTS):
        super().__init__()
        self.cfg, self.channels = cfg, channels
        self.t_min, self.t_max, self.pts = t_min, t_max, pts

    def run(self):
        result: dict = {}
        ut0, ut1 = UTCDateTime(self.t_min), UTCDateTime(self.t_max)
        span_sec = self.t_max - self.t_min
        for ch in self.channels:
            try:
                st = get_waveforms(self.cfg, ch, ut0, ut1)
                if not st:
                    continue
                tr = st.merge(method=1)[0]
                tr.detrend("demean")
                raw = tr.data.astype(float)
                n   = len(raw)

                # Two-stage max-abs bucketing so spikes are never missed
                MAX_STAGE1 = 200_000
                if n > MAX_STAGE1:
                    s1  = n // MAX_STAGE1
                    nb1 = n // s1
                    blk = raw[:nb1 * s1].reshape(nb1, s1)
                    raw = np.abs(blk).max(axis=1)
                    n   = len(raw)
                else:
                    raw = np.abs(raw)   # unsigned from here

                nb   = min(self.pts, n)
                step = max(1, n // nb)
                nb   = n // step
                chunk = raw[:nb * step].reshape(nb, step)
                env   = chunk.max(axis=1)  # unsigned max per bucket

                # AGC: 6-hour sliding window
                dt_env   = span_sec / nb
                agc_half = max(3, min(nb // 4, int(3 * 3600 / max(dt_env, 1.0))))
                if agc_half >= 1 and nb >= 5:
                    cs  = np.concatenate([[0.0], np.cumsum(env)])
                    idx = np.arange(nb)
                    lo  = np.maximum(0, idx - agc_half)
                    hi  = np.minimum(nb, idx + agc_half + 1)
                    envelope = (cs[hi] - cs[lo]) / (hi - lo).astype(float)
                    floor    = max(float(np.median(envelope)) * 0.05, 1e-12)
                    env      = env / np.maximum(envelope, floor)

                # Normalize so 90th-pct background ≈ 0.35; spikes reach 1.0
                pos  = env[env > 0]
                p90  = float(np.percentile(pos, 90)) if len(pos) else 1.0
                scale = p90 / 0.35 if p90 > 1e-12 else 1.0
                env   = np.clip(env / scale, 0.0, 1.0)

                tarr = np.linspace(
                    tr.stats.starttime.timestamp,
                    tr.stats.endtime.timestamp,
                    nb,
                )
                result[ch.seed_id] = (tarr, env)
            except Exception:
                pass
        self.data_ready.emit(result)


# ── minimap strip ─────────────────────────────────────────────────────────────

class _MinimapWidget(QWidget):
    """Fixed-height overview strip with RMS envelopes and draggable view box."""

    jump_requested = pyqtSignal(float)   # epoch t_center

    def __init__(self, channels: list[ChannelInfo], t_min: float, t_max: float,
                 parent=None):
        super().__init__(parent)
        self._channels = list(channels)
        self._t_min    = t_min
        self._t_max    = t_max
        self._data: dict = {}
        self._view: Optional[tuple[float, float]] = None

        self.setFixedHeight(MINI_H)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMouseTracking(True)

    def set_data(self, data: dict):
        self._data = data
        self.update()

    def set_view(self, t0: float, t1: float):
        self._view = (t0, t1)
        self.update()

    def set_channels(self, channels: list[ChannelInfo]):
        self._channels = list(channels)
        self.update()

    def _t_to_x(self, t: float) -> float:
        w = self.width() - LABEL_W
        if self._t_max <= self._t_min or w <= 0:
            return float(LABEL_W)
        return LABEL_W + (t - self._t_min) / (self._t_max - self._t_min) * w

    def paintEvent(self, _ev):
        p = QPainter(self)
        w, h = self.width(), self.height()

        p.fillRect(0, 0, w, h, C_MINI_BG)
        p.fillRect(0, 0, LABEL_W, h, C_BG_LABEL)

        # RMS envelopes
        n = max(len(self._channels), 1)
        slot = (h - 4) / n
        for i, ch in enumerate(self._channels):
            if ch.seed_id not in self._data:
                continue
            tarr, rms = self._data[ch.seed_id]
            if len(tarr) < 2:
                continue
            y_base = 2 + i * slot

            # Vectorized time→x mapping (avoids Python loop over tarr)
            w_plot = w - LABEL_W
            if self._t_max > self._t_min and w_plot > 0:
                xs = LABEL_W + (tarr - self._t_min) / (self._t_max - self._t_min) * w_plot
            else:
                xs = np.full(len(tarr), float(LABEL_W))
            ys = y_base + slot * (1.0 - rms * 0.95)

            poly_x = np.concatenate([[xs[0]], xs, [xs[-1]]])
            poly_y = np.concatenate([[y_base + slot], ys, [y_base + slot]])

            clr = QColor("#555555")
            clr.setAlphaF(0.45)
            poly = _make_poly(poly_x, poly_y)
            p.setBrush(QBrush(clr))
            p.setPen(Qt.NoPen)
            p.drawPolygon(poly)

        # View box
        if self._view is not None:
            t0, t1 = self._view
            x0 = int(self._t_to_x(t0))
            x1 = int(self._t_to_x(t1))
            x0 = max(LABEL_W, min(w - 1, x0))
            x1 = max(LABEL_W, min(w - 1, x1))
            p.fillRect(x0, 0, x1 - x0, h, C_MINI_FILL)
            p.setPen(QPen(C_MINI_EDGE, 1))
            p.setBrush(Qt.NoBrush)
            p.drawRect(x0, 0, x1 - x0, h - 1)

        # Left label
        p.fillRect(0, 0, LABEL_W, h, C_BG_LABEL)
        p.setPen(QColor("#888888"))
        p.setFont(QFont("sans-serif", 8))
        p.drawText(QRect(0, 0, LABEL_W - 4, h),
                   Qt.AlignVCenter | Qt.AlignRight, "Overview ")

        # Bottom border
        p.setPen(QPen(C_DIVIDER, 1))
        p.drawLine(0, h - 1, w, h - 1)

    def mousePressEvent(self, ev):
        if ev.x() > LABEL_W and self._t_max > self._t_min:
            w = self.width() - LABEL_W
            frac = (ev.x() - LABEL_W) / w
            t = self._t_min + frac * (self._t_max - self._t_min)
            self.jump_requested.emit(t)


# ── main trace widget ─────────────────────────────────────────────────────────

class _TraceWidget(QWidget):
    """Scrollable stacked trace view with bottom time ruler.

    Renders entirely with QPainter — no matplotlib dependency.
    """

    view_changed   = pyqtSignal(float, float)   # (t_start, t_end)
    cursor_moved   = pyqtSignal(float)          # epoch
    layout_changed = pyqtSignal(int, int, int)  # (n_total, n_vis, scroll_top)

    def __init__(self, channels: list[ChannelInfo], parent=None):
        super().__init__(parent)
        self._channels:  list[ChannelInfo] = list(channels)
        self._data:      dict              = {}
        self._loading:   bool              = False
        self._t_start    = 0.0
        self._t_end      = 0.0
        self._scroll_top = 0
        self._cursor_t:  Optional[float]   = None

        self._drag_x0:  Optional[float] = None
        self._drag_t0:  Optional[float] = None
        self._drag_t1:  Optional[float] = None

        self._zoom_x0:  Optional[float] = None  # Ctrl+drag rubber-band start pixel
        self._zoom_x1:  float           = 0.0   # rubber-band live end pixel

        self._picks: list = []  # [(seed_id, epoch_float, phase_str), ...]

        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

    # ── geometry helpers ──────────────────────────────────────────────────

    def _trace_h(self) -> int:
        return max(0, self.height() - RULER_H)

    def _n_vis(self) -> int:
        th = self._trace_h()
        return max(1, th // TRACK_H)

    def _vis_range(self) -> tuple[int, int]:
        nv = self._n_vis()
        i0 = self._scroll_top
        i1 = min(i0 + nv, len(self._channels))
        return i0, i1

    def _span(self) -> float:
        return max(MIN_SPAN, self._t_end - self._t_start)

    def _x_to_t(self, x: float) -> float:
        w = self.width() - LABEL_W
        if w <= 0:
            return self._t_start
        return self._t_start + (x - LABEL_W) / w * self._span()

    def _t_to_x(self, t: float) -> int:
        w = self.width() - LABEL_W
        if w <= 0 or self._span() == 0:
            return LABEL_W
        return int(LABEL_W + (t - self._t_start) / self._span() * w)

    # ── public API ────────────────────────────────────────────────────────

    def set_channels(self, channels: list[ChannelInfo]):
        self._channels = list(channels)
        self._scroll_top = 0
        self.update()
        self._emit_layout()

    def set_view(self, t0: float, t1: float):
        self._t_start = t0
        self._t_end   = t1
        self.update()

    def plot_data(self, data: dict):
        self._loading = False
        self._data    = data
        self.update()
        self._emit_layout()

    def show_loading(self):
        self._loading = True
        self.update()

    def set_scroll_top(self, n: int):
        n = max(0, min(n, max(0, len(self._channels) - self._n_vis())))
        self._scroll_top = n
        self.update()

    def current_view(self) -> tuple[float, float]:
        return self._t_start, self._t_end

    def set_picks(self, picks: list) -> None:
        """Set pick markers: list of (seed_id, epoch_float, phase_str)."""
        self._picks = list(picks)
        self.update()

    # ── painting ──────────────────────────────────────────────────────────

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)

        w, h    = self.width(), self.height()
        trace_h = self._trace_h()
        span    = self._span()
        w_plot  = w - LABEL_W

        # backgrounds
        p.fillRect(0, 0, w, trace_h, C_BG)
        p.fillRect(0, trace_h, w, RULER_H, C_RULER_BG)
        p.fillRect(0, 0, LABEL_W, trace_h, C_BG_LABEL)

        if not self._channels:
            p.setPen(C_LOADING)
            p.setFont(QFont("sans-serif", 10))
            p.drawText(QRect(0, 0, w, trace_h), Qt.AlignCenter,
                       "No channels — configure archive_dir in Settings")
            self._draw_ruler(p, w, h, span, w_plot, [])
            return

        # ── vertical time grid ──────────────────────────────────────────
        tick_xs: list[tuple[int, float]] = []
        if span > 0 and w_plot > 0:
            interval = _nice_interval(span, w_plot)
            t_first  = math.ceil(self._t_start / interval) * interval
            t = t_first
            while t <= self._t_end + interval * 0.01:
                x = self._t_to_x(t)
                if LABEL_W <= x <= w:
                    tick_xs.append((x, t))
                    p.setPen(QPen(C_GRID, 1))
                    p.drawLine(x, 0, x, trace_h)
                t += interval

        # ── tracks ──────────────────────────────────────────────────────
        font_lbl = QFont("monospace", 8)
        font_msg = QFont("sans-serif", 8)
        i0, i1 = self._vis_range()

        for slot, idx in enumerate(range(i0, i1)):
            ch = self._channels[idx]
            y0 = slot * TRACK_H
            y1 = y0 + TRACK_H
            ym = y0 + TRACK_H // 2

            if y1 > trace_h:
                break

            # alternating row tint
            if slot % 2:
                p.fillRect(LABEL_W, y0, w_plot, TRACK_H, C_BG_ALT)

            # row divider
            p.setPen(QPen(C_DIVIDER, 1))
            p.drawLine(0, y0, w, y0)

            # zero line
            p.setPen(QPen(C_ZERO, 1))
            p.drawLine(LABEL_W, ym, w, ym)

            # label panel: left accent stripe + seed-id text
            p.fillRect(0, y0 + 1, 3, TRACK_H - 2, QColor("#999999"))
            p.setFont(font_lbl)
            p.setPen(QColor("#333333"))
            p.drawText(QRect(8, y0, LABEL_W - 12, TRACK_H),
                       Qt.AlignVCenter | Qt.AlignLeft, ch.seed_id)

            # waveform or status
            if self._loading:
                p.setFont(font_msg)
                p.setPen(C_LOADING)
                p.drawText(QRect(LABEL_W + 8, y0, w_plot - 16, TRACK_H),
                           Qt.AlignVCenter, "Loading…")
            elif ch.seed_id in self._data:
                self._draw_trace(p, idx, ch, y0, ym, w_plot, span)
            else:
                p.setFont(font_msg)
                p.setPen(C_NO_DATA)
                p.drawText(QRect(LABEL_W + 8, y0, w_plot - 16, TRACK_H),
                           Qt.AlignVCenter, "— no data in window —")

            # pick markers (always on top of waveform)
            self._draw_picks(p, ch, y0, y1)

        # bottom track border
        n_shown = min(i1 - i0, self._n_vis())
        bot = n_shown * TRACK_H
        if bot < trace_h:
            p.fillRect(LABEL_W, bot, w_plot, trace_h - bot, C_BG)
        p.setPen(QPen(C_DIVIDER, 1))
        p.drawLine(0, trace_h, w, trace_h)

        # ── cursor line ──────────────────────────────────────────────────
        if self._cursor_t is not None and span > 0:
            cx = self._t_to_x(self._cursor_t)
            if LABEL_W < cx < w:
                p.setPen(QPen(QColor("#00000028"), 1))
                p.drawLine(cx, 0, cx, trace_h)

        # ── rubber-band zoom (ruler-drag or Ctrl+drag) ───────────────────
        if self._zoom_x0 is not None:
            x_lo = int(min(self._zoom_x0, self._zoom_x1))
            x_hi = int(max(self._zoom_x0, self._zoom_x1))
            x_lo = max(LABEL_W, x_lo)
            x_hi = min(w, x_hi)
            if x_hi > x_lo:
                # Blue fill + border across the trace area
                p.fillRect(x_lo, 0, x_hi - x_lo, trace_h, QColor(30, 100, 200, 35))
                p.setPen(QPen(QColor("#1565c0"), 1))
                p.setBrush(Qt.NoBrush)
                p.drawRect(x_lo, 0, x_hi - x_lo, trace_h - 1)
                # Also highlight the ruler so the selection is obvious there too
                ruler_y = h - RULER_H
                p.fillRect(x_lo, ruler_y, x_hi - x_lo, RULER_H,
                           QColor(30, 100, 200, 70))
                p.setPen(QPen(QColor("#1565c0"), 2))
                p.drawLine(x_lo, ruler_y, x_lo, h)
                p.drawLine(x_hi, ruler_y, x_hi, h)

        # ── ruler ────────────────────────────────────────────────────────
        self._draw_ruler(p, w, h, span, w_plot, tick_xs)

    def _draw_trace(self, p: QPainter, idx: int, ch: ChannelInfo,
                    y0: int, ym: int, w_plot: int, span: float):
        tarr, darr = self._data[ch.seed_id]
        if len(tarr) < 2:
            return

        # clip to visible window + small margin
        margin = span * 0.02
        mask   = (tarr >= self._t_start - margin) & (tarr <= self._t_end + margin)
        tv     = tarr[mask]
        dv     = darr[mask]
        if len(tv) < 2:
            return

        # Normalise to track height.  Data is already demeaned by the loader,
        # but clip the mean of the visible window to handle any residual offset.
        dv  = dv - dv.mean()
        amp = np.ptp(dv)
        if amp > 0:
            dn = dv / (amp / 2) * 0.85
        else:
            dn = np.zeros_like(dv)

        half = TRACK_H / 2 - 4
        xv   = LABEL_W + (tv - self._t_start) / span * w_plot
        yv   = ym - dn * half

        poly = _make_poly(xv, yv)
        clr  = _clr(idx)
        p.setPen(QPen(clr, 0.9))
        p.drawPolyline(poly)

    def _draw_picks(self, p: QPainter, ch: ChannelInfo, y0: int, y1: int) -> None:
        if not self._picks:
            return
        parts  = ch.seed_id.split(".")
        ch_ns  = f"{parts[0]}.{parts[1]}" if len(parts) >= 2 else ch.seed_id
        font_p = QFont("monospace", 7, QFont.Bold)
        p.setFont(font_p)
        for seed_id, t, phase in self._picks:
            if t < self._t_start or t > self._t_end:
                continue
            pk    = seed_id.split(".")
            pk_ns = f"{pk[0]}.{pk[1]}" if len(pk) >= 2 else seed_id
            if pk_ns != ch_ns:
                continue
            px = self._t_to_x(t)
            if px <= LABEL_W or px >= self.width():
                continue
            phase_u = phase.upper()
            if phase_u.startswith("P"):
                clr = QColor("#1565c0")
            elif phase_u.startswith("S"):
                clr = QColor("#c62828")
            else:
                clr = QColor("#777777")
            p.setPen(QPen(clr, 1))
            p.drawLine(px, y0 + 1, px, y1 - 1)
            p.setPen(clr)
            p.drawText(px + 2, y0 + 10, phase)

    def _draw_ruler(self, p: QPainter, w: int, h: int, span: float,
                    w_plot: int, tick_xs: list):
        ruler_y = h - RULER_H

        p.fillRect(0, ruler_y, LABEL_W, RULER_H, C_BG_LABEL)
        p.fillRect(LABEL_W, ruler_y, w_plot, RULER_H, C_RULER_BG)

        # baseline
        p.setPen(QPen(C_RULER_TK, 1))
        p.drawLine(LABEL_W, ruler_y, w, ruler_y)

        if not tick_xs:
            return

        font = QFont("sans-serif", 8)
        p.setFont(font)
        fm   = QFontMetrics(font)

        interval  = span / max(len(tick_xs), 1)
        prev_date = ""

        for x, t in tick_xs:
            # tick mark
            p.setPen(QPen(C_RULER_TK, 1))
            p.drawLine(x, ruler_y, x, ruler_y + 7)

            # time label — centre on tick, clamp to widget
            label = _fmt_tick(t, interval)
            lw    = fm.horizontalAdvance(label)
            lx    = max(LABEL_W, min(w - lw - 2, x - lw // 2))
            p.setPen(C_RULER_FG)
            p.drawText(lx, ruler_y + 20, label)

            # date label when it changes
            dt        = datetime.fromtimestamp(t, tz=timezone.utc)
            date_str  = dt.strftime("%Y-%m-%d")
            if date_str != prev_date:
                p.setPen(QColor("#999999"))
                date_font = QFont("sans-serif", 7)
                p.setFont(date_font)
                p.drawText(x + 2, ruler_y + 34, date_str)
                p.setFont(font)
                prev_date = date_str

        # start-time label in label panel
        if self._t_start:
            dt0 = datetime.fromtimestamp(self._t_start, tz=timezone.utc)
            p.setPen(QColor("#aaaaaa"))
            p.drawText(QRect(2, ruler_y + 2, LABEL_W - 4, RULER_H - 4),
                       Qt.AlignTop | Qt.AlignRight,
                       dt0.strftime("%H:%M:%S"))

    # ── interactions ──────────────────────────────────────────────────────

    def wheelEvent(self, ev):
        dy = ev.angleDelta().y()
        dx = ev.angleDelta().x()
        if dy != 0 and abs(dy) >= abs(dx):
            # Vertical scroll → cursor-anchored zoom (continuous power formula:
            # works for both notched wheels and trackpad sub-notch events).
            t0, t1 = self.current_view()
            cx  = ev.pos().x()
            mid = self._x_to_t(cx) if LABEL_W < cx < self.width() else (t0 + t1) / 2
            factor = ZOOM_WHEEL ** (-dy / 120.0)   # dy>0 → zoom in, dy<0 → zoom out
            span   = max(MIN_SPAN, (t1 - t0) * factor)
            frac   = (mid - t0) / (t1 - t0) if (t1 - t0) > 0 else 0.5
            new_t0 = mid - frac * span
            self._set_view_emit(new_t0, new_t0 + span)
        elif dx != 0:
            # Horizontal two-finger swipe → pan
            t0, t1 = self.current_view()
            dt = -dx / 120.0 * (t1 - t0) * 0.25
            self._set_view_emit(t0 + dt, t1 + dt)
        ev.accept()

    def mousePressEvent(self, ev):
        x, y = ev.x(), ev.y()
        trace_h = self._trace_h()

        if y >= trace_h:
            # ── click in ruler → start rubber-band zoom (no modifier needed)
            if ev.button() == Qt.LeftButton and x > LABEL_W:
                self._zoom_x0 = float(x)
                self._zoom_x1 = float(x)
            return

        if x <= LABEL_W:
            return

        if ev.button() == Qt.RightButton:
            # Right-click in trace area → zoom out 2× anchored at cursor
            t0, t1 = self.current_view()
            mid  = self._x_to_t(x)
            span = (t1 - t0) * 2.0
            frac = max(0.1, min(0.9, (mid - t0) / max(t1 - t0, 1e-6)))
            new_t0 = mid - frac * span
            self._set_view_emit(new_t0, new_t0 + span)

        elif ev.button() == Qt.LeftButton:
            if ev.modifiers() & Qt.ControlModifier:
                # Ctrl+drag → rubber-band zoom in trace area
                self._zoom_x0 = float(x)
                self._zoom_x1 = float(x)
            else:
                # Plain drag → pan
                self._drag_x0 = float(x)
                self._drag_t0 = self._t_start
                self._drag_t1 = self._t_end

    def mouseDoubleClickEvent(self, ev):
        # Cancel any pan started by the first click of the double-click
        self._drag_x0 = self._drag_t0 = self._drag_t1 = None
        x, y = ev.x(), ev.y()
        if ev.button() == Qt.LeftButton and x > LABEL_W and y < self._trace_h():
            # Double-click → zoom in 2× anchored at cursor
            t0, t1 = self.current_view()
            mid  = self._x_to_t(x)
            span = max(MIN_SPAN, (t1 - t0) / 2.0)
            frac = max(0.1, min(0.9, (mid - t0) / max(t1 - t0, 1e-6)))
            new_t0 = mid - frac * span
            self._set_view_emit(new_t0, new_t0 + span)

    def mouseMoveEvent(self, ev):
        x = float(ev.x())
        y = float(ev.y())
        trace_h = self._trace_h()

        # Cursor shape: ↔ over ruler (hints it's draggable), closed hand while panning
        if y >= trace_h:
            self.setCursor(Qt.SizeHorCursor)
        elif self._drag_x0 is not None:
            self.setCursor(Qt.ClosedHandCursor)
        else:
            self.unsetCursor()

        # Time cursor (status bar)
        if x > LABEL_W and y < trace_h:
            self._cursor_t = self._x_to_t(x)
            self.cursor_moved.emit(self._cursor_t)

        # Pan update
        if self._drag_x0 is not None and self._drag_t0 is not None:
            dx = x - self._drag_x0
            w  = self.width() - LABEL_W
            if w > 0:
                dt = dx / w * self._span()
                self._t_start = self._drag_t0 - dt
                self._t_end   = self._drag_t1 - dt

        # Rubber-band: track raw pixel (works from both trace area and ruler)
        if self._zoom_x0 is not None:
            self._zoom_x1 = max(float(LABEL_W), x)

        self.update()

    def mouseReleaseEvent(self, ev):
        if ev.button() != Qt.LeftButton:
            return
        if self._zoom_x0 is not None:
            t0 = self._x_to_t(self._zoom_x0)
            t1 = self._x_to_t(self._zoom_x1)
            if abs(t1 - t0) >= MIN_SPAN:
                a, b = sorted([t0, t1])
                self._set_view_emit(a, b)
            self._zoom_x0 = None
            self.update()
        elif self._drag_x0 is not None:
            self._emit_view()
        self._drag_x0 = self._drag_t0 = self._drag_t1 = None
        self.unsetCursor()

    def leaveEvent(self, _ev):
        self._cursor_t = None
        self.unsetCursor()
        self.update()

    def resizeEvent(self, _ev):
        self._clamp_scroll()
        self._emit_layout()

    # ── internal ─────────────────────────────────────────────────────────

    def _set_view_emit(self, t0: float, t1: float):
        self._t_start = t0
        self._t_end   = t1
        self.update()
        self._emit_view()

    def _emit_view(self):
        self.view_changed.emit(self._t_start, self._t_end)

    def _emit_layout(self):
        self.layout_changed.emit(
            len(self._channels), self._n_vis(), self._scroll_top,
        )

    def _clamp_scroll(self):
        n = len(self._channels)
        nv = self._n_vis()
        self._scroll_top = max(0, min(self._scroll_top, max(0, n - nv)))


# ── main window ───────────────────────────────────────────────────────────────

class WaveformWindow(QMainWindow):
    """Snuffler-style standalone waveform browser."""

    def __init__(
        self,
        cfg: dict,
        channels: Optional[list[ChannelInfo]] = None,
        t_center: Optional[float] = None,
        t_span:   float = 3600.0,
        picks:    Optional[list] = None,
        repick_fn = None,
        t_min_full: Optional[float] = None,
        t_max_full: Optional[float] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.cfg = cfg
        self._picks    = picks or []
        self._repick_fn = repick_fn

        self._all_channels: list[ChannelInfo] = []
        self._channels:     list[ChannelInfo] = []
        self._z_only = False

        self._loader:    Optional[_DataLoader]    = None
        self._mm_loader: Optional[_MinimapLoader] = None

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.timeout.connect(self._trigger_load)

        if channels is not None:
            self._all_channels = list(channels)
        else:
            self._all_channels = self._scan_archive()
        self._channels = list(self._all_channels)

        self._t_min, self._t_max = self._archive_extent()
        # Allow caller to pin minimap x-extent to the archive browse range
        if t_min_full is not None:
            self._t_min = t_min_full
        if t_max_full is not None:
            self._t_max = t_max_full

        if t_center is None:
            t_center = (self._t_min + self._t_max) / 2
        self._t_start = t_center - t_span / 2
        self._t_end   = t_center + t_span / 2

        self._build_ui()
        self._traces.set_channels(self._channels)
        self._traces.set_view(self._t_start, self._t_end)
        self._minimap.set_view(self._t_start, self._t_end)
        self._update_status_time()
        self._load_minimap()
        self._trigger_load()

    # ── helpers ───────────────────────────────────────────────────────────

    def _scan_archive(self) -> list[ChannelInfo]:
        root = self.cfg.get("archive_dir", "")
        fmt  = self.cfg.get("archive_format", "SDS")
        if not root:
            return []
        idx = ArchiveIndex.scan_sds(root) if fmt == "SDS" else ArchiveIndex.scan_flat(root)
        return list(idx.channels)

    def _archive_extent(self) -> tuple[float, float]:
        if self._all_channels:
            tmin = min(c.start.timestamp for c in self._all_channels)
            tmax = max(c.end.timestamp   for c in self._all_channels) + 86400
        else:
            now  = time.time()
            tmin, tmax = now - 86400, now
        return tmin, tmax

    @staticmethod
    def _filter_z(chs: list[ChannelInfo]) -> list[ChannelInfo]:
        z = [c for c in chs if c.channel.endswith("Z")]
        return z if z else chs

    # ── UI construction ───────────────────────────────────────────────────

    def _build_ui(self):
        self.setWindowTitle("Waveform Browser")
        self.resize(1300, max(540, len(self._channels) * TRACK_H + RULER_H + MINI_H + 80))
        self.setStyleSheet(
            "QMainWindow,QWidget { background:#f5f5f5; color:#333333; }"
            "QToolBar { background:#eeeeee; border-bottom:1px solid #cccccc; spacing:4px; }"
            "QToolBar QLabel { color:#666666; font-size:10px; padding:0 6px; }"
            "QStatusBar { background:#f0f0f0; color:#777777; font-size:10px; }"
            "QScrollBar:vertical { background:#eeeeee; width:12px; }"
            "QScrollBar::handle:vertical { background:#bbbbbb; min-height:20px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }"
        )

        # ── toolbar ──────────────────────────────────────────────────────
        tb = QToolBar("nav", self)
        tb.setMovable(False)
        self.addToolBar(tb)

        def _btn(label: str, tip: str, fn) -> QAction:
            a = QAction(label, self)
            a.setToolTip(tip)
            a.triggered.connect(fn)
            tb.addAction(a)
            return a

        _btn("◀",    "Pan left  (←)",        self._pan_left)
        _btn("▶",    "Pan right (→)",        self._pan_right)
        _btn("−",    "Zoom out  (−)",        self._zoom_out)
        _btn("+",    "Zoom in   (+/=)",      self._zoom_in)
        _btn("Fit",  "Fit archive  (f)",     self._fit_all)
        tb.addSeparator()
        self._z_act = _btn("Z Only", "Toggle Z/all  (z)",  self._toggle_z)
        tb.addSeparator()
        if self._repick_fn is not None:
            repick_act = QAction("Repick in scolv →", self)
            repick_act.setToolTip("Open this event in scolv for manual repicking")
            repick_act.triggered.connect(self._repick_fn)
            tb.addAction(repick_act)
            tb.addSeparator()
        self._time_lbl = QLabel("–")
        tb.addWidget(self._time_lbl)

        hint = QLabel(
            "  scroll: zoom · drag: pan · ruler-drag: zoom region · "
            "dbl-click: zoom in · right-click: zoom out · f: fit"
        )
        hint.setStyleSheet("color:#aaaaaa; font-size:9px;")
        tb.addWidget(hint)

        # ── central ───────────────────────────────────────────────────────
        central = QWidget()
        vb = QVBoxLayout(central)
        vb.setContentsMargins(0, 0, 0, 0)
        vb.setSpacing(0)

        # minimap
        self._minimap = _MinimapWidget(
            self._channels, self._t_min, self._t_max, parent=central,
        )
        self._minimap.jump_requested.connect(self._on_minimap_jump)
        vb.addWidget(self._minimap)

        # traces + scrollbar
        trace_row = QHBoxLayout()
        trace_row.setContentsMargins(0, 0, 0, 0)
        trace_row.setSpacing(0)

        self._traces = _TraceWidget(self._channels, parent=central)
        self._traces.view_changed.connect(self._on_view_changed)
        self._traces.cursor_moved.connect(self._on_cursor)
        self._traces.layout_changed.connect(self._on_layout_changed)
        if self._picks:
            self._traces.set_picks(self._picks)
        trace_row.addWidget(self._traces, 1)

        self._vscroll = QScrollBar(Qt.Vertical)
        self._vscroll.setRange(0, 0)
        self._vscroll.valueChanged.connect(self._traces.set_scroll_top)
        trace_row.addWidget(self._vscroll)

        vb.addLayout(trace_row, 1)
        self.setCentralWidget(central)

        # ── status bar ────────────────────────────────────────────────────
        sb = QStatusBar(self)
        self.setStatusBar(sb)
        self._stat_lbl   = QLabel("Ready.")
        self._cursor_lbl = QLabel("")
        self._cursor_lbl.setStyleSheet("color:#555577;")
        sb.addWidget(self._stat_lbl)
        sb.addPermanentWidget(self._cursor_lbl)

    # ── view control ──────────────────────────────────────────────────────

    def _pan_left(self):
        t0, t1 = self._traces.current_view()
        d = (t1 - t0) * PAN_F
        self._apply_view(t0 - d, t1 - d)

    def _pan_right(self):
        t0, t1 = self._traces.current_view()
        d = (t1 - t0) * PAN_F
        self._apply_view(t0 + d, t1 + d)

    def _zoom_in(self):
        t0, t1 = self._traces.current_view()
        mid  = (t0 + t1) / 2
        span = max(MIN_SPAN, (t1 - t0) / ZOOM_F)
        self._apply_view(mid - span / 2, mid + span / 2)

    def _zoom_out(self):
        t0, t1 = self._traces.current_view()
        mid  = (t0 + t1) / 2
        span = (t1 - t0) * ZOOM_F
        self._apply_view(mid - span / 2, mid + span / 2)

    def _fit_all(self):
        self._apply_view(self._t_min, self._t_max)

    def navigate_to(self, t0: float, t1: float) -> None:
        """Jump to [t0, t1] (epoch seconds). Called from the archive browse panel."""
        self._apply_view(t0, t1)
        self.raise_()
        self.activateWindow()

    def _toggle_z(self):
        self._z_only   = not self._z_only
        self._z_act.setText("All Comps" if self._z_only else "Z Only")
        self._channels = (
            self._filter_z(self._all_channels) if self._z_only
            else list(self._all_channels)
        )
        self._traces.set_channels(self._channels)
        self._minimap.set_channels(self._channels)
        t0, t1 = self._traces.current_view()
        self._traces.set_view(t0, t1)
        self._trigger_load()

    def _apply_view(self, t0: float, t1: float):
        span = max(MIN_SPAN, t1 - t0)
        self._t_start = t0
        self._t_end   = t0 + span
        self._traces.set_view(self._t_start, self._t_end)
        self._minimap.set_view(self._t_start, self._t_end)
        self._update_status_time()
        self._debounce.start(DEBOUNCE)

    # ── signal handlers ───────────────────────────────────────────────────

    @pyqtSlot(float, float)
    def _on_view_changed(self, t0: float, t1: float):
        self._t_start = t0
        self._t_end   = t1
        self._minimap.set_view(t0, t1)
        self._update_status_time()
        self._debounce.start(DEBOUNCE)

    @pyqtSlot(float)
    def _on_cursor(self, t: float):
        dt = datetime.fromtimestamp(t, tz=timezone.utc)
        self._cursor_lbl.setText(
            "  " + dt.strftime("%Y-%m-%d  %H:%M:%S.%f UTC")[:-3]
        )

    @pyqtSlot(float)
    def _on_minimap_jump(self, t_center: float):
        t0, t1 = self._traces.current_view()
        half = (t1 - t0) / 2
        self._apply_view(t_center - half, t_center + half)

    @pyqtSlot(int, int, int)
    def _on_layout_changed(self, n_total: int, n_vis: int, scroll_top: int):
        max_scroll = max(0, n_total - n_vis)
        self._vscroll.setRange(0, max_scroll)
        self._vscroll.setPageStep(n_vis)
        # block signals to avoid re-triggering set_scroll_top
        self._vscroll.blockSignals(True)
        self._vscroll.setValue(scroll_top)
        self._vscroll.blockSignals(False)
        self._vscroll.setHidden(max_scroll == 0)

    def keyPressEvent(self, ev):
        k = ev.key()
        if   k == Qt.Key_Left:                       self._pan_left()
        elif k == Qt.Key_Right:                      self._pan_right()
        elif k in (Qt.Key_Plus, Qt.Key_Equal):       self._zoom_in()
        elif k == Qt.Key_Minus:                      self._zoom_out()
        elif k == Qt.Key_F:                          self._fit_all()
        elif k == Qt.Key_R:                          self._trigger_load()
        elif k == Qt.Key_Z:                          self._toggle_z()
        elif k == Qt.Key_Space:                      self._pan_right_full()
        elif k == Qt.Key_B:                          self._pan_left_full()
        elif k == Qt.Key_Up:                         self._scroll_ch(-1)
        elif k == Qt.Key_Down:                       self._scroll_ch(+1)
        elif k == Qt.Key_PageUp:                     self._scroll_ch(-self._traces._n_vis())
        elif k == Qt.Key_PageDown:                   self._scroll_ch(+self._traces._n_vis())
        else:                                        super().keyPressEvent(ev)

    def _pan_right_full(self):
        t0, t1 = self._traces.current_view()
        d = t1 - t0
        self._apply_view(t0 + d, t1 + d)

    def _pan_left_full(self):
        t0, t1 = self._traces.current_view()
        d = t1 - t0
        self._apply_view(t0 - d, t1 - d)

    def _scroll_ch(self, delta: int):
        top = self._traces._scroll_top + delta
        self._traces.set_scroll_top(top)
        self._on_layout_changed(
            len(self._channels),
            self._traces._n_vis(),
            self._traces._scroll_top,
        )

    # ── data loading ──────────────────────────────────────────────────────

    def _load_minimap(self):
        if not self._all_channels:
            return
        if self._mm_loader and self._mm_loader.isRunning():
            return
        self._mm_loader = _MinimapLoader(
            self.cfg, self._all_channels, self._t_min, self._t_max,
        )
        self._mm_loader.data_ready.connect(self._minimap.set_data)
        self._mm_loader.start()

    def _trigger_load(self):
        if not self._channels:
            return
        if self._loader and self._loader.isRunning():
            self._loader.data_ready.disconnect()
            self._loader.quit()
            self._loader = None

        t0 = max(self._t_start, self._t_min - 86400)
        t1 = min(self._t_end,   self._t_max + 86400)
        if t1 <= t0:
            return

        span  = t1 - t0
        decim = max(1, int(span / MAX_PTS))
        self._traces.show_loading()
        self._stat_lbl.setText(
            f"Loading {_fmt_span(span)} window  (decimation ≈ {decim}×)…"
        )

        self._loader = _DataLoader(self.cfg, self._channels, t0, t1, MAX_PTS)
        self._loader.data_ready.connect(self._on_data_ready)
        self._loader.start()

    @pyqtSlot(dict)
    def _on_data_ready(self, data: dict):
        self._traces.plot_data(data)
        span  = self._t_end - self._t_start
        decim = max(1, int(span / MAX_PTS))
        pts   = sum(len(v[1]) for v in data.values())
        self._stat_lbl.setText(
            f"{len(data)}/{len(self._channels)} ch loaded"
            f"  ·  {_fmt_span(span)}"
            f"  ·  decim ≈ {decim}×"
            f"  ·  {pts:,} pts"
        )

    def _update_status_time(self):
        t0, t1 = self._t_start, self._t_end
        fmt = "%Y-%m-%d %H:%M:%S"
        s = datetime.fromtimestamp(t0, tz=timezone.utc).strftime(fmt)
        e = datetime.fromtimestamp(t1, tz=timezone.utc).strftime(fmt)
        self._time_lbl.setText(f"{s}  –  {e}  ({_fmt_span(t1 - t0)})")
