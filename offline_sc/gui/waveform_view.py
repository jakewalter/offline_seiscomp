"""Reusable matplotlib-in-PyQt5 waveform canvas.

Supports:
  - Stacked traces (one per channel), normalized or absolute amplitude
  - Click-to-pick (P / S / custom phase)
  - Drag-select time window → emits signal
  - Zoom / pan via matplotlib toolbar
"""
from __future__ import annotations

from typing import Optional

import numpy as np
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.backends.backend_qt5agg import NavigationToolbar2QT as NavToolbar
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from obspy import Stream, UTCDateTime
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QSizePolicy, QVBoxLayout, QWidget


_PHASE_COLORS = {
    "P": "#2196F3",
    "S": "#F44336",
    "Pn": "#03A9F4",
    "Sn": "#FF5722",
}
_DEFAULT_PICK_COLOR = "#9C27B0"


class WaveformCanvas(FigureCanvas):
    """Single matplotlib canvas with stacked seismic traces."""

    time_selected = pyqtSignal(float, float)   # (starttime_epoch, endtime_epoch)
    pick_added = pyqtSignal(str, float, str)    # (seed_id, time_epoch, phase)

    def __init__(self, parent=None):
        self.fig = Figure(figsize=(12, 6), facecolor="#1e1e2e")
        super().__init__(self.fig)
        self.setParent(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.updateGeometry()

        self._stream: Optional[Stream] = None
        self._axes: list = []
        self._picks: list[dict] = []  # {seed_id, time, phase, line}
        self._pick_phase = "P"
        self._picking_mode = False

        self._drag_start: Optional[float] = None
        self._drag_rect: Optional[Rectangle] = None

        self.mpl_connect("button_press_event", self._on_press)
        self.mpl_connect("button_release_event", self._on_release)
        self.mpl_connect("motion_notify_event", self._on_motion)

    # ------------------------------------------------------------------ public

    def set_pick_phase(self, phase: str) -> None:
        self._pick_phase = phase

    def set_picking_mode(self, enabled: bool) -> None:
        self._picking_mode = enabled

    def plot_stream(
        self,
        stream: Stream,
        normalize: bool = True,
        color: str = "#00e5ff",
        linewidth: float = 0.6,
    ) -> None:
        self._stream = stream.copy()
        self._picks = []
        self.fig.clear()
        self._axes = []

        if not stream:
            self.draw()
            return

        traces = sorted(stream, key=lambda tr: tr.id)
        n = len(traces)
        for i, tr in enumerate(traces):
            ax = self.fig.add_subplot(n, 1, i + 1)
            self._axes.append((ax, tr.id))
            ax.set_facecolor("#13131f")
            for spine in ax.spines.values():
                spine.set_color("#444")

            data = tr.data.astype(float)
            if normalize and data.ptp() > 0:
                data = data / data.ptp()

            times = tr.times("matplotlib")
            ax.plot(times, data, color=color, linewidth=linewidth, rasterized=True)
            ax.set_ylabel(tr.id, fontsize=7, color="#ccc", rotation=0,
                          labelpad=60, va="center")
            ax.yaxis.set_label_position("left")
            ax.tick_params(colors="#888", labelsize=7)
            ax.xaxis_date()

            if i < n - 1:
                ax.set_xticklabels([])

        self.fig.autofmt_xdate(rotation=20, ha="right")
        self.fig.tight_layout(pad=0.3, h_pad=0.1)
        self.draw()

    def add_pick(self, seed_id: str, time_epoch: float, phase: str) -> None:
        from offline_sc.utils.mpl_dates import epoch_to_mpl
        color = _PHASE_COLORS.get(phase, _DEFAULT_PICK_COLOR)
        t_mpl = epoch_to_mpl(time_epoch)
        for ax, ax_id in self._axes:
            if seed_id in ax_id or ax_id in seed_id:
                line = ax.axvline(t_mpl, color=color, linewidth=1.2,
                                  linestyle="--", alpha=0.9)
                ax.text(t_mpl, ax.get_ylim()[1], phase, color=color,
                        fontsize=7, va="top", ha="left")
                self._picks.append(
                    {"seed_id": seed_id, "time": time_epoch,
                     "phase": phase, "line": line}
                )
        self.draw()

    def clear_picks(self) -> None:
        for p in self._picks:
            try:
                p["line"].remove()
            except Exception:
                pass
        self._picks = []
        self.draw()

    def get_picks(self) -> list[dict]:
        return [
            {"seed_id": p["seed_id"], "time": p["time"], "phase": p["phase"]}
            for p in self._picks
        ]

    # ------------------------------------------------------------------ events

    def _on_press(self, event):
        if event.inaxes is None:
            return
        if self._picking_mode and event.button == 1:
            self._do_pick(event)
        elif not self._picking_mode and event.button == 1:
            self._drag_start = event.xdata

    def _on_motion(self, event):
        if self._drag_start is None or event.inaxes is None or self._picking_mode:
            return
        if self._drag_rect:
            self._drag_rect.remove()
            self._drag_rect = None
        x0 = min(self._drag_start, event.xdata)
        w = abs(event.xdata - self._drag_start)
        ax = event.inaxes
        y0, y1 = ax.get_ylim()
        self._drag_rect = Rectangle(
            (x0, y0), w, y1 - y0,
            color="#ffffff", alpha=0.15, zorder=5,
        )
        ax.add_patch(self._drag_rect)
        self.draw()

    def _on_release(self, event):
        if self._drag_start is None or event.inaxes is None or self._picking_mode:
            self._drag_start = None
            return
        x1 = event.xdata
        x0 = self._drag_start
        self._drag_start = None
        if self._drag_rect:
            self._drag_rect.remove()
            self._drag_rect = None
        self.draw()

        from offline_sc.utils.mpl_dates import mpl_to_epoch
        t0, t1 = sorted([mpl_to_epoch(x0), mpl_to_epoch(x1)])
        if t1 - t0 > 0.01:
            self.time_selected.emit(t0, t1)

    def _do_pick(self, event):
        from offline_sc.utils.mpl_dates import mpl_to_epoch
        t_epoch = mpl_to_epoch(event.xdata)
        # Find which trace axis was clicked
        for ax, seed_id in self._axes:
            if ax == event.inaxes:
                self.add_pick(seed_id, t_epoch, self._pick_phase)
                self.pick_added.emit(seed_id, t_epoch, self._pick_phase)
                break


class WaveformWidget(QWidget):
    """Full widget: canvas + matplotlib navigation toolbar."""

    time_selected = pyqtSignal(float, float)
    pick_added = pyqtSignal(str, float, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.canvas = WaveformCanvas(self)
        self.toolbar = NavToolbar(self.canvas, self)
        self.toolbar.setStyleSheet("background:#1e1e2e; color:#ccc;")

        layout.addWidget(self.toolbar)
        layout.addWidget(self.canvas)

        self.canvas.time_selected.connect(self.time_selected)
        self.canvas.pick_added.connect(self.pick_added)

    def plot_stream(self, stream: Stream, **kwargs) -> None:
        self.canvas.plot_stream(stream, **kwargs)

    def set_picking_mode(self, enabled: bool) -> None:
        self.canvas.set_picking_mode(enabled)

    def set_pick_phase(self, phase: str) -> None:
        self.canvas.set_pick_phase(phase)

    def add_pick(self, seed_id: str, time_epoch: float, phase: str) -> None:
        self.canvas.add_pick(seed_id, time_epoch, phase)

    def get_picks(self) -> list[dict]:
        return self.canvas.get_picks()

    def clear_picks(self) -> None:
        self.canvas.clear_picks()
