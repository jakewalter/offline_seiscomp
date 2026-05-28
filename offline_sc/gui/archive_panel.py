"""Archive Browser Panel.

Overview plot: year-scale, heavily decimated RMS envelopes, one row per channel.
Drag to select a time window, then open it in the WaveformWindow browser.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.backends.backend_qt5agg import NavigationToolbar2QT as NavToolbar
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from obspy import UTCDateTime
from PyQt5.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from offline_sc.core import archive as arc_core
from offline_sc.gui.waveform_window import WaveformWindow


# ─────────────────────────────────────── AGC helper ───────────────────────────

def _apply_agc(raw: np.ndarray, n_samples: int, agc_half: int) -> np.ndarray:
    """Sliding mean-abs AGC: divide each sample by local envelope.

    agc_half is the one-sided window in samples (total window = 2*agc_half+1).
    Floors at 5 % of the median envelope so silent gaps don't explode.
    """
    if n_samples < 5 or agc_half < 1:
        return raw
    cs  = np.concatenate([[0.0], np.cumsum(np.abs(raw))])
    idx = np.arange(n_samples)
    lo  = np.maximum(0, idx - agc_half)
    hi  = np.minimum(n_samples, idx + agc_half + 1)
    envelope = (cs[hi] - cs[lo]) / (hi - lo).astype(float)
    floor    = max(float(np.median(envelope)) * 0.05, 1e-12)
    return raw / np.maximum(envelope, floor)


# ─────────────────────────────────────── background workers ────────────────────

class _ScanWorker(QThread):
    finished = pyqtSignal(object)  # ArchiveIndex
    error = pyqtSignal(str)

    def __init__(self, root: str, fmt: str):
        super().__init__()
        self.root = root
        self.fmt = fmt

    def run(self):
        try:
            if self.fmt == "SDS":
                idx = arc_core.ArchiveIndex.scan_sds(self.root)
            else:
                idx = arc_core.ArchiveIndex.scan_flat(self.root)
            self.finished.emit(idx)
        except Exception as exc:
            self.error.emit(str(exc))


class _OverviewWorker(QThread):
    finished = pyqtSignal(object)   # list of (seed_id, times_arr, rms_arr)
    progress = pyqtSignal(int)
    error = pyqtSignal(str)

    def __init__(self, cfg: dict, channels: list, t0: UTCDateTime, t1: UTCDateTime,
                 target_pts: int = 2000):
        super().__init__()
        self.cfg = cfg
        self.channels = channels
        self.t0 = t0
        self.t1 = t1
        self.target_pts = target_pts

    def run(self):
        results = []
        n = len(self.channels)
        for i, ch in enumerate(self.channels):
            try:
                st = arc_core.get_waveforms(self.cfg, ch, self.t0, self.t1)
                if st:
                    st.merge(method=1, fill_value=0)
                    tr = st[0]
                    raw = tr.data.astype(float)
                    raw -= raw.mean()
                    n_raw = len(raw)

                    # Two-stage max-abs bucket decimation.
                    # Stage 1: if data is huge, bring to ~500 k samples first
                    # (max-abs within each block so spikes are never missed).
                    MAX_STAGE1 = 500_000
                    if n_raw > MAX_STAGE1:
                        s1   = n_raw // MAX_STAGE1
                        nb1  = n_raw // s1
                        blk  = raw[:nb1 * s1].reshape(nb1, s1)
                        idx1 = np.abs(blk).argmax(axis=1)
                        raw  = blk[np.arange(nb1), idx1]
                        n_raw = len(raw)

                    # Stage 2: unsigned max-abs per display bucket.
                    # Using the unsigned envelope means every earthquake spike
                    # is a clear positive excursion — signed waveform at this
                    # decimation level just looks like noise oscillating around 0.
                    n_buckets = min(self.target_pts, n_raw)
                    if n_buckets < 2:
                        results.append((ch.seed_id, np.array([]), np.array([])))
                        self.progress.emit(int((i + 1) / n * 100))
                        continue
                    step = max(1, n_raw // n_buckets)
                    nb   = n_raw // step
                    blk  = raw[:nb * step].reshape(nb, step)
                    env  = np.abs(blk).max(axis=1)  # unsigned peak per bucket

                    # AGC: 6-hour sliding window in bucket-sample space.
                    # After AGC: quiet noise ≈ 1.0, earthquakes >> 1.0.
                    span_sec = float(self.t1 - self.t0)
                    dt_env   = span_sec / nb
                    agc_half = max(3, min(nb // 4,
                                         int(3 * 3600 / max(dt_env, 1.0))))
                    env = _apply_agc(env, nb, agc_half)

                    # Normalize so the 90th-percentile background maps to 0.35.
                    # This leaves 65% of the y-range for spikes above background.
                    pos = env[env > 0]
                    p90 = float(np.percentile(pos, 90)) if len(pos) else 1.0
                    scale = p90 / 0.35 if p90 > 1e-12 else 1.0
                    env = np.clip(env / scale, 0.0, 1.0)

                    times = np.linspace(
                        tr.stats.starttime.matplotlib_date,
                        tr.stats.endtime.matplotlib_date,
                        nb,
                    )
                    results.append((ch.seed_id, times, env))
                else:
                    results.append((ch.seed_id, np.array([]), np.array([])))
            except Exception:
                results.append((ch.seed_id, np.array([]), np.array([])))
            self.progress.emit(int((i + 1) / n * 100))
        self.finished.emit(results)


# ─────────────────────────────────────── overview canvas ───────────────────────

_CLICK_THRESH_DAYS = 1.0 / 48  # 30 minutes — below this a release is a click


class OverviewCanvas(FigureCanvas):
    """Year-scale overview: one horizontal trace per channel with RMS envelope."""

    window_selected = pyqtSignal(float, float)  # (t0_mpl, t1_mpl) drag range
    click_selected  = pyqtSignal(float)          # t_mpl single-click centre

    def __init__(self, parent=None):
        self.fig = Figure(figsize=(14, 5), facecolor="#f5f5f5")
        super().__init__(self.fig)
        self.setParent(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self._data: list = []   # [(seed_id, times, rms)]
        self._axes: list = []
        self._drag_start: Optional[float] = None
        self._drag_rect: Optional[Rectangle] = None
        self._sel_rect_artists: list = []
        self._events: list = []          # [(t_mpl, magnitude), …]
        self._event_artists: list = []   # matplotlib artists for event markers

        self.mpl_connect("button_press_event", self._on_press)
        self.mpl_connect("button_release_event", self._on_release)
        self.mpl_connect("motion_notify_event", self._on_motion)

    def plot_overview(self, data: list) -> None:
        """data: list of (seed_id, times_arr, rms_arr)"""
        self._data = data
        self.fig.clear()
        self._axes = []
        self._sel_rect_artists = []

        if not data:
            self.draw()
            return

        n = len(data)
        for i, (seed_id, times, ydata) in enumerate(data):
            ax = self.fig.add_subplot(n, 1, i + 1)
            ax.set_facecolor("white")
            for sp in ax.spines.values():
                sp.set_color("#cccccc")
                sp.set_linewidth(0.5)
            ax.tick_params(colors="#666666", labelsize=6, width=0.5)

            if len(times) > 0:
                # Filled envelope: spikes immediately visible as positive excursions.
                # Earthquakes spike toward 1.0; background noise sits at ~0.3-0.4
                # after AGC+percentile normalization done in the worker.
                ax.fill_between(times, 0, ydata,
                                color="#1a4f7a", alpha=0.65,
                                linewidth=0, rasterized=True)
                ax.plot(times, ydata, color="#0d3558", linewidth=0.35,
                        alpha=0.8, rasterized=True)
                ax.axhline(0, color="#cccccc", linewidth=0.4, zorder=0)
            ax.set_ylim(-0.04, 1.12)
            ax.set_yticks([])
            ax.set_ylabel(seed_id, fontsize=6, color="#555555", rotation=0,
                          labelpad=70, va="center")
            ax.xaxis_date()
            if i < n - 1:
                ax.set_xticklabels([])
            self._axes.append(ax)

        self.fig.autofmt_xdate(rotation=15, ha="right")
        self.fig.tight_layout(pad=0.2, h_pad=0.05)
        self._draw_event_markers()
        self.draw()

    def set_events(self, events: list) -> None:
        """Supply catalog events as [(t_mpl, magnitude), …].  Redraws immediately."""
        self._events = list(events)
        if self._axes:
            self._draw_event_markers()
            self.draw()

    def _draw_event_markers(self) -> None:
        """Draw small magnitude-scaled flags at each event time on every subplot."""
        for art in self._event_artists:
            try:
                art.remove()
            except Exception:
                pass
        self._event_artists = []

        if not self._events or not self._axes:
            return

        times = np.array([t for t, _ in self._events])
        mags  = np.array([m for _, m in self._events])

        # Magnitude → (color, marker size, zorder) groups
        groups = [
            (mags >= 5.0, "#e53935", 9),   # M5+ red
            ((mags >= 4.0) & (mags < 5.0), "#fb8c00", 6),   # M4–5 orange
            ((mags >= 3.0) & (mags < 4.0), "#fdd835", 4),   # M3–4 yellow
            ((mags >= 2.0) & (mags < 3.0), "#66bb6a", 3),   # M2–3 green
            (mags < 2.0, "#aaaaaa", 2),                      # <M2 gray
        ]

        for ax in self._axes:
            _, y1 = ax.get_ylim()
            flag_y = y1 * 0.96  # near the very top of the envelope range
            for mask, color, ms in groups:
                if not np.any(mask):
                    continue
                sc = ax.scatter(
                    times[mask], np.full(mask.sum(), flag_y),
                    marker="v", s=ms, c=color, zorder=20,
                    alpha=0.85, clip_on=True,
                )
                self._event_artists.append(sc)

    def zoom_to_archive(self) -> None:
        """Set x-axis to the full waveform data extent."""
        if not self._axes or not self._data:
            return
        t_vals = [times for _, times, _ in self._data if len(times) > 1]
        if not t_vals:
            return
        t0 = min(t[0]  for t in t_vals)
        t1 = max(t[-1] for t in t_vals)
        margin = (t1 - t0) * 0.02
        for ax in self._axes:
            ax.set_xlim(t0 - margin, t1 + margin)
        self.draw()

    def zoom_to_catalog(self) -> None:
        """Set x-axis to the time range of loaded catalog events."""
        if not self._axes or not self._events:
            return
        times = [t for t, _ in self._events]
        t0, t1 = min(times), max(times)
        margin = max((t1 - t0) * 0.05, 1.0 / 24)  # ≥1-hour margin
        for ax in self._axes:
            ax.set_xlim(t0 - margin, t1 + margin)
        self.draw()

    def highlight_window(self, t0_mpl: float, t1_mpl: float) -> None:
        for art in self._sel_rect_artists:
            try:
                art.remove()
            except Exception:
                pass
        self._sel_rect_artists = []
        for ax in self._axes:
            y0, y1 = ax.get_ylim()
            r = Rectangle((t0_mpl, y0), t1_mpl - t0_mpl, y1 - y0,
                           color="#1565c0", alpha=0.18, zorder=5)
            ax.add_patch(r)
            self._sel_rect_artists.append(r)
        self.draw()

    def _on_press(self, event):
        if event.inaxes is None or event.button != 1:
            return
        self._drag_start = event.xdata

    def _on_motion(self, event):
        if self._drag_start is None or event.inaxes is None:
            return
        for art in self._sel_rect_artists:
            try:
                art.remove()
            except Exception:
                pass
        self._sel_rect_artists = []
        if self._drag_rect:
            try:
                self._drag_rect.remove()
            except Exception:
                pass
        x0 = min(self._drag_start, event.xdata)
        w = abs(event.xdata - self._drag_start)
        ax = self._axes[0] if self._axes else event.inaxes
        y0, y1 = ax.get_ylim()
        for a in self._axes:
            yy0, yy1 = a.get_ylim()
            r = Rectangle((x0, yy0), w, yy1 - yy0, color="#1565c0",
                           alpha=0.15, zorder=5)
            a.add_patch(r)
            self._sel_rect_artists.append(r)
        self.draw()

    def _on_release(self, event):
        if self._drag_start is None:
            return
        if event.inaxes is None or event.xdata is None:
            self._drag_start = None
            return
        x1 = event.xdata
        x0 = self._drag_start
        self._drag_start = None
        t0, t1 = sorted([x0, x1])
        if t1 - t0 < _CLICK_THRESH_DAYS:
            # Single click — emit centre time
            self.click_selected.emit((t0 + t1) / 2)
        else:
            self.window_selected.emit(t0, t1)


# ─────────────────────────────────────── main panel ───────────────────────────

class ArchiveBrowserPanel(QWidget):
    """Full Archive Browser with overview + detail + picking."""

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._archive_index: Optional[arc_core.ArchiveIndex] = None
        self._selected_channels: list[arc_core.ChannelInfo] = []
        self._scan_worker: Optional[_ScanWorker] = None
        self._overview_worker: Optional[_OverviewWorker] = None
        self._waveform_windows: list = []  # keep alive
        self._active_viewer: Optional[WaveformWindow] = None  # reuse on click/drag
        self._window_t0: Optional[float] = None
        self._window_t1: Optional[float] = None

        self._build_ui()

    def _build_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(4, 4, 4, 4)
        root_layout.setSpacing(4)

        # ── top toolbar ──────────────────────────────────────────────────
        top_bar = QHBoxLayout()

        self._dir_label = QLabel("No archive loaded")
        self._dir_label.setStyleSheet("color:#666666; font-size:11px;")

        btn_open = QPushButton("Open Archive…")
        btn_open.setToolTip("Select waveform archive directory")
        btn_open.clicked.connect(self._open_archive)

        self._fmt_combo = QComboBox()
        self._fmt_combo.addItems(["SDS", "MSEED_FLAT"])
        self._fmt_combo.setToolTip("Archive format")
        self._fmt_combo.setCurrentText(self.cfg.get("archive_format", "SDS"))

        btn_scan = QPushButton("Scan")
        btn_scan.setToolTip("Scan/refresh channel list")
        btn_scan.clicked.connect(self._scan_archive)

        self._progress = QProgressBar()
        self._progress.setFixedWidth(120)
        self._progress.setValue(0)
        self._progress.setVisible(False)

        top_bar.addWidget(btn_open)
        top_bar.addWidget(QLabel("Format:"))
        top_bar.addWidget(self._fmt_combo)
        top_bar.addWidget(btn_scan)
        top_bar.addWidget(self._dir_label, 1)
        top_bar.addWidget(self._progress)

        root_layout.addLayout(top_bar)

        # ── main splitter: channel list | plots ──────────────────────────
        h_split = QSplitter(Qt.Horizontal)

        # ── channel list ─────────────────────────────────────────────────
        left = QWidget()
        left_v = QVBoxLayout(left)
        left_v.setContentsMargins(0, 0, 0, 0)

        lbl = QLabel("Channels")
        lbl.setStyleSheet("font-weight:bold; color:#333333; padding:4px;")
        left_v.addWidget(lbl)

        self._chan_list = QListWidget()
        self._chan_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._chan_list.setStyleSheet(
            "background:#ffffff; color:#222222; font-size:11px; border:none;"
        )
        self._chan_list.itemSelectionChanged.connect(self._on_channel_selection)
        left_v.addWidget(self._chan_list)

        btn_load_overview = QPushButton("Load Overview")
        btn_load_overview.setToolTip(
            "Load decimated year-scale overview for selected channels"
        )
        btn_load_overview.clicked.connect(self._load_overview)
        left_v.addWidget(btn_load_overview)

        h_split.addWidget(left)
        h_split.setStretchFactor(0, 0)

        # ── right side: stacked overview + detail ────────────────────────
        right = QWidget()
        right_v = QVBoxLayout(right)
        right_v.setContentsMargins(0, 0, 0, 0)
        right_v.setSpacing(2)

        # Overview canvas + toolbar
        ov_group = QGroupBox("Overview  (click: 1-hour window · drag: exact range)")
        ov_group.setStyleSheet(
            "QGroupBox { color:#444444; border:1px solid #cccccc; margin-top:6px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; }"
        )
        ov_layout = QVBoxLayout(ov_group)
        ov_layout.setContentsMargins(2, 8, 2, 2)
        self._overview_canvas = OverviewCanvas()
        self._overview_canvas.setMinimumHeight(180)
        self._ov_toolbar = NavToolbar(self._overview_canvas, self)
        self._ov_toolbar.setStyleSheet("background:#eeeeee; color:#333333;")
        ov_layout.addWidget(self._ov_toolbar)
        ov_layout.addWidget(self._overview_canvas)
        self._overview_canvas.window_selected.connect(self._on_window_selected)
        self._overview_canvas.click_selected.connect(self._on_click_selected)
        right_v.addWidget(ov_group, 2)

        # Selected window info + open viewer
        win_bar = QHBoxLayout()
        self._time_label = QLabel("Click or drag overview to open waveform viewer")
        self._time_label.setStyleSheet("color:#666666; font-size:10px;")

        self._btn_open_viewer = QPushButton("Open Waveform Viewer →")
        self._btn_open_viewer.setToolTip(
            "Open a full waveform browser for the selected window (Snuffler-style)"
        )
        self._btn_open_viewer.setEnabled(False)
        self._btn_open_viewer.setStyleSheet(
            "QPushButton { background:#1565c0; color:white; padding:4px 14px; "
            "border-radius:3px; }"
            "QPushButton:hover { background:#0d47a1; }"
            "QPushButton:disabled { background:#333; color:#666; }"
        )
        self._btn_open_viewer.clicked.connect(self._open_waveform_viewer)

        btn_open_all = QPushButton("Browse Full Archive")
        btn_open_all.setToolTip("Open waveform viewer spanning the entire archive")
        btn_open_all.setStyleSheet(
            "QPushButton { background:#2e7d32; color:white; padding:4px 14px; "
            "border-radius:3px; }"
            "QPushButton:hover { background:#1b5e20; }"
        )
        btn_open_all.clicked.connect(self._open_full_archive_viewer)

        btn_zoom_arc = QPushButton("Zoom: Archive")
        btn_zoom_arc.setToolTip("Fit overview x-axis to full waveform data extent")
        btn_zoom_arc.setStyleSheet(
            "QPushButton { padding:4px 10px; border:1px solid #aaaaaa; "
            "background:#f0f0f0; border-radius:3px; }"
            "QPushButton:hover { background:#e0e0e0; }"
        )
        btn_zoom_arc.clicked.connect(self._overview_canvas.zoom_to_archive)

        self._btn_zoom_cat = QPushButton("Zoom: Catalog")
        self._btn_zoom_cat.setToolTip("Fit overview x-axis to catalog events time range")
        self._btn_zoom_cat.setEnabled(False)
        self._btn_zoom_cat.setStyleSheet(
            "QPushButton { padding:4px 10px; border:1px solid #aaaaaa; "
            "background:#f0f0f0; border-radius:3px; }"
            "QPushButton:hover { background:#e0e0e0; }"
            "QPushButton:disabled { color:#aaaaaa; }"
        )
        self._btn_zoom_cat.clicked.connect(self._overview_canvas.zoom_to_catalog)

        win_bar.addWidget(self._time_label, 1)
        win_bar.addWidget(btn_zoom_arc)
        win_bar.addWidget(self._btn_zoom_cat)
        win_bar.addWidget(self._btn_open_viewer)
        win_bar.addWidget(btn_open_all)
        right_v.addLayout(win_bar)

        h_split.addWidget(right)
        h_split.setStretchFactor(1, 1)

        root_layout.addWidget(h_split, 1)

        # ── status bar ────────────────────────────────────────────────────
        self._status = QLabel("Ready.")
        self._status.setStyleSheet(
            "color:#777777; font-size:10px; padding:2px 4px;"
            "border-top:1px solid #cccccc;"
        )
        root_layout.addWidget(self._status)

    # ─────────────────────────────────── archive ops ──────────────────────────

    def _open_archive(self):
        d = QFileDialog.getExistingDirectory(
            self, "Select Archive Directory",
            self.cfg.get("archive_dir", str(Path.home()))
        )
        if d:
            self.cfg["archive_dir"] = d
            self._dir_label.setText(d)
            self._scan_archive()

    def _scan_archive(self):
        root = self.cfg.get("archive_dir", "")
        if not root:
            self._open_archive()
            return
        fmt = self._fmt_combo.currentText()
        self.cfg["archive_format"] = fmt
        self._status.setText(f"Scanning {root} …")
        self._progress.setVisible(True)
        self._progress.setRange(0, 0)
        self._chan_list.clear()

        self._scan_worker = _ScanWorker(root, fmt)
        self._scan_worker.finished.connect(self._on_scan_done)
        self._scan_worker.error.connect(self._on_worker_error)
        self._scan_worker.start()

    @pyqtSlot(object)
    def _on_scan_done(self, idx: arc_core.ArchiveIndex):
        self._archive_index = idx
        self._chan_list.clear()
        for ch in idx.channels:
            item = QListWidgetItem(
                f"{ch.seed_id}  [{str(ch.start)[:10]} – {str(ch.end)[:10]}]"
            )
            item.setData(Qt.UserRole, ch)
            self._chan_list.addItem(item)
        self._progress.setVisible(False)
        self._status.setText(
            f"Scanned {len(idx.channels)} channels in {self.cfg['archive_dir']}"
        )

    # ─────────────────────────────────── channel selection ────────────────────

    def _on_channel_selection(self):
        self._selected_channels = [
            item.data(Qt.UserRole)
            for item in self._chan_list.selectedItems()
        ]

    # ─────────────────────────────────── overview ─────────────────────────────

    def _load_overview(self):
        if not self._selected_channels:
            QMessageBox.information(self, "No channels", "Select channels first.")
            return

        # Determine time span from selected channels
        t0 = min(ch.start for ch in self._selected_channels)
        t1 = max(ch.end for ch in self._selected_channels)
        t1 = t1 + 86400  # include end day

        self._status.setText("Loading overview…")
        self._progress.setVisible(True)
        self._progress.setRange(0, 100)

        self._overview_worker = _OverviewWorker(
            self.cfg, self._selected_channels, t0, t1
        )
        self._overview_worker.finished.connect(self._on_overview_done)
        self._overview_worker.progress.connect(self._progress.setValue)
        self._overview_worker.error.connect(self._on_worker_error)
        self._overview_worker.start()

    @pyqtSlot(object)
    def _on_overview_done(self, data):
        self._overview_canvas.plot_overview(data)
        self._progress.setVisible(False)
        self._status.setText(f"Overview loaded for {len(data)} channels.")

    # ─────────────────────────────────── window selection ─────────────────────

    @pyqtSlot(float, float)
    def _on_window_selected(self, t0_mpl: float, t1_mpl: float):
        from matplotlib.dates import num2date
        from offline_sc.utils.mpl_dates import mpl_to_epoch
        self._window_t0 = t0_mpl
        self._window_t1 = t1_mpl
        dt0 = num2date(t0_mpl)
        dt1 = num2date(t1_mpl)
        dur = (dt1 - dt0).total_seconds()
        self._time_label.setText(
            f"{dt0.strftime('%Y-%m-%d %H:%M:%S')} → {dt1.strftime('%Y-%m-%d %H:%M:%S')}"
            f"  ({dur:.1f} s)"
        )
        self._overview_canvas.highlight_window(t0_mpl, t1_mpl)
        self._btn_open_viewer.setEnabled(True)
        self._open_or_navigate(mpl_to_epoch(t0_mpl), mpl_to_epoch(t1_mpl))

    @pyqtSlot(float)
    def _on_click_selected(self, t_mpl: float):
        from offline_sc.utils.mpl_dates import mpl_to_epoch
        t_center = mpl_to_epoch(t_mpl)
        self._open_or_navigate(t_center - 1800.0, t_center + 1800.0)

    def _open_or_navigate(self, t0: float, t1: float) -> None:
        """Open a WaveformWindow for [t0, t1] or update the existing one."""
        channels = self._selected_channels or (
            self._archive_index.channels if self._archive_index else []
        )
        if not channels:
            return

        # Pin minimap to the full archive extent so it matches the overview
        t_min_full = t_max_full = None
        if self._archive_index:
            t_min_full = min(c.start.timestamp for c in self._archive_index.channels)
            t_max_full = max(c.end.timestamp   for c in self._archive_index.channels) + 86400

        if (self._active_viewer is not None
                and not self._active_viewer.isHidden()):
            self._active_viewer.navigate_to(t0, t1)
        else:
            t_center = (t0 + t1) / 2
            t_span   = max(t1 - t0, 60.0)
            win = WaveformWindow(
                self.cfg,
                channels=channels,
                t_center=t_center,
                t_span=t_span,
                t_min_full=t_min_full,
                t_max_full=t_max_full,
            )
            win.setWindowTitle("Waveform Browser — Archive")
            win.show()
            self._active_viewer = win
            self._waveform_windows.append(win)

    # ─────────────────────────────────── waveform viewer ─────────────────────

    def _open_waveform_viewer(self):
        if self._window_t0 is None:
            return
        from offline_sc.utils.mpl_dates import mpl_to_epoch
        self._open_or_navigate(
            mpl_to_epoch(self._window_t0), mpl_to_epoch(self._window_t1)
        )

    def _open_full_archive_viewer(self):
        channels = self._selected_channels or (
            self._archive_index.channels if self._archive_index else []
        )
        if not channels:
            QMessageBox.information(self, "No archive",
                                    "Open and scan an archive first.")
            return
        t_min_full = t_max_full = None
        if self._archive_index:
            t_min_full = min(c.start.timestamp for c in self._archive_index.channels)
            t_max_full = max(c.end.timestamp   for c in self._archive_index.channels) + 86400
        win = WaveformWindow(
            self.cfg, channels=channels,
            t_min_full=t_min_full, t_max_full=t_max_full,
        )
        win.setWindowTitle("Waveform Browser — Full Archive")
        win.show()
        self._active_viewer = win
        self._waveform_windows.append(win)

    # ─────────────────────────────────── error handling ───────────────────────

    @pyqtSlot(str)
    def _on_worker_error(self, msg: str):
        self._progress.setVisible(False)
        self._status.setText(f"Error: {msg}")
        QMessageBox.warning(self, "Error", msg)

    # ─────────────────────────────────── public API ───────────────────────────

    def set_catalog(self, cat) -> None:
        """Receive an ObsPy Catalog and overlay event flags on the overview."""
        from matplotlib.dates import date2num
        events = []
        for ev in cat:
            try:
                orig = ev.preferred_origin() or ev.origins[0]
                t_mpl = date2num(orig.time.datetime)
                mag = 0.0
                if ev.magnitudes:
                    m_obj = ev.preferred_magnitude() or ev.magnitudes[0]
                    mag = float(m_obj.mag) if m_obj.mag is not None else 0.0
                events.append((t_mpl, mag))
            except (IndexError, AttributeError):
                pass
        self._overview_canvas.set_events(events)
        self._btn_zoom_cat.setEnabled(bool(events))
        self._status.setText(f"{len(events)} catalog events overlaid on overview.")

    def update_config(self, cfg: dict) -> None:
        self.cfg = cfg
        fmt = cfg.get("archive_format", "SDS")
        self._fmt_combo.setCurrentText(fmt)
        root = cfg.get("archive_dir", "")
        if root:
            self._dir_label.setText(root)
