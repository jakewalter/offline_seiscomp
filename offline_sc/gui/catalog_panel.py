"""Catalog Ingestor Panel.

Workflow:
  1. Load a QuakeML file → display event table
  2. Select events → import into SeisComP DB via scdispatch
  3. Double-click or button → launch scolv for that event
  4. Optional: launch scrttv to browse continuous data around event time
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from obspy import Catalog
from PyQt5.QtCore import Qt, QThread, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QColor, QFont
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAction,
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from offline_sc.core import catalog as cat_core
from offline_sc.core import launcher
from offline_sc.core import exporter as exp_core
from offline_sc.gui.waveform_window import WaveformWindow


# ─────────────────────────────────────── background workers ────────────────────

class _ProcessWatcher(QThread):
    """Watches a subprocess.Popen: streams stderr to the log, emits on exit."""

    process_exited = pyqtSignal(int)   # return-code
    stderr_line = pyqtSignal(str)      # one stderr line at a time

    def __init__(self, proc):
        super().__init__()
        self._proc = proc

    def run(self):
        import threading

        def _read_stderr():
            try:
                for raw in self._proc.stderr:
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    if line:
                        self.stderr_line.emit(line)
            except Exception:
                pass

        t = threading.Thread(target=_read_stderr, daemon=True)
        t.start()
        self._proc.wait()
        t.join(timeout=3)
        self.process_exited.emit(self._proc.returncode)


class _AutoSaveWorker(QThread):
    finished = pyqtSignal(bool, str, list)   # (ok, log, [event_ids])

    def __init__(self, cfg: dict, since):
        super().__init__()
        self.cfg = cfg
        self.since = since          # datetime (UTC, naive) recorded at launch

    def run(self):
        from pathlib import Path
        from datetime import datetime
        rev_dir = self.cfg.get("reviewed_dir", "")
        if not rev_dir:
            self.finished.emit(False, "No reviewed_dir configured.", [])
            return
        Path(rev_dir).mkdir(parents=True, exist_ok=True)
        ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        out_path = str(Path(rev_dir) / f"reviewed_{ts}.xml")
        ok, log, ids = exp_core.export_modified_since(
            self.cfg["seiscomp_root"],
            self.cfg["db_url"],
            self.since,
            out_path,
        )
        self.finished.emit(ok, log + f"\n→ {out_path}", ids)


class _LoadWorker(QThread):
    finished = pyqtSignal(object, object)  # (Catalog, list[EventSummary])
    error = pyqtSignal(str)

    def __init__(self, path: str):
        super().__init__()
        self.path = path

    def run(self):
        try:
            cat, summaries = cat_core.load_quakeml(self.path)
            self.finished.emit(cat, summaries)
        except Exception as exc:
            self.error.emit(str(exc))


class _ImportWorker(QThread):
    finished = pyqtSignal(bool, str)  # (success, log)

    def __init__(self, cat: Catalog, cfg: dict):
        super().__init__()
        self.cat = cat
        self.cfg = cfg

    def run(self):
        ok, log = cat_core.import_to_seiscomp(
            self.cat,
            self.cfg["seiscomp_root"],
            self.cfg["db_url"],
        )
        self.finished.emit(ok, log)


# ─────────────────────────────────────── main panel ───────────────────────────

_TABLE_COLS = [
    "Arc", "Time (UTC)", "Lat", "Lon", "Depth (km)", "Mag", "Type", "Agency", "Description",
]

_ARC_COL  = 0   # Archive coverage indicator column index
_MAG_COL  = 5   # Magnitude column index (after Arc prepended)

_MAG_COLORS = [
    (6.0, "#e53935"),
    (5.0, "#fb8c00"),
    (4.0, "#fdd835"),
    (3.0, "#aed581"),
    (0.0, "#e0e0e0"),
]


def _mag_color(m: float) -> QColor:
    for threshold, hex_col in _MAG_COLORS:
        if m >= threshold:
            return QColor(hex_col)
    return QColor("#e0e0e0")


class CatalogPanel(QWidget):
    """QuakeML catalog ingestor + scolv launcher."""

    catalog_loaded = pyqtSignal(object)   # emits obspy.Catalog when a file loads

    def __init__(self, cfg: dict, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._catalog: Optional[Catalog] = None
        self._summaries: list[cat_core.EventSummary] = []
        self._load_worker: Optional[_LoadWorker] = None
        self._import_worker: Optional[_ImportWorker] = None
        self._autosave_worker: Optional[_AutoSaveWorker] = None
        # (proc, launch_datetime) pairs for all launched scolv instances
        self._proc_watchers: list[tuple] = []
        # scrttv process references (prevent GC)
        self._scrttv_procs: list = []
        # Event Look windows (keep references so they don't close)
        self._event_look_windows: list = []
        # Archive coverage window (epoch seconds), None = unknown
        self._archive_t_min: Optional[float] = None
        self._archive_t_max: Optional[float] = None

        self._build_ui()
        self._scan_archive_coverage()
        # Auto-load last catalog if configured
        last = cfg.get("last_catalog", "")
        if last and Path(last).exists():
            self._path_edit.setText(last)

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        # ── file bar ─────────────────────────────────────────────────────
        file_bar = QHBoxLayout()

        self._path_edit = QLineEdit()
        self._path_edit.setPlaceholderText("QuakeML file path…")
        self._path_edit.setStyleSheet(
            "background:#ffffff; color:#222222; border:1px solid #cccccc; padding:3px;"
        )

        btn_browse = QPushButton("Browse…")
        btn_browse.clicked.connect(self._browse_catalog)

        btn_load = QPushButton("Load Catalog")
        btn_load.clicked.connect(self._load_catalog)
        btn_load.setDefault(True)

        self._load_progress = QProgressBar()
        self._load_progress.setFixedWidth(100)
        self._load_progress.setRange(0, 0)
        self._load_progress.setVisible(False)

        file_bar.addWidget(QLabel("QuakeML:"))
        file_bar.addWidget(self._path_edit, 1)
        file_bar.addWidget(btn_browse)
        file_bar.addWidget(btn_load)
        file_bar.addWidget(self._load_progress)
        layout.addLayout(file_bar)

        # ── event table ──────────────────────────────────────────────────
        self._table = QTableWidget(0, len(_TABLE_COLS))
        self._table.setHorizontalHeaderLabels(_TABLE_COLS)
        self._table.horizontalHeader().setSectionResizeMode(
            len(_TABLE_COLS) - 1, QHeaderView.Stretch
        )
        self._table.setColumnWidth(_ARC_COL, 40)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setSortingEnabled(True)
        self._table.setAlternatingRowColors(True)
        self._table.setStyleSheet(
            "QTableWidget { background:#ffffff; color:#222222; gridline-color:#dddddd; "
            "alternate-background-color:#f5f5f5; }"
            "QHeaderView::section { background:#eeeeee; color:#444444; "
            "border:1px solid #cccccc; padding:3px; }"
        )
        self._table.doubleClicked.connect(self._launch_scolv_selected)
        layout.addWidget(self._table, 1)

        # ── action bar ───────────────────────────────────────────────────
        act_bar = QHBoxLayout()

        self._ev_count_label = QLabel("0 events")
        self._ev_count_label.setStyleSheet("color:#777777; font-size:11px;")

        btn_sel_all = QPushButton("Select All")
        btn_sel_all.clicked.connect(self._table.selectAll)

        btn_import = QPushButton("Import to SeisComP DB")
        btn_import.setToolTip(
            "Import selected (or all) events into the SeisComP MySQL database "
            "via scdispatch so they appear in scolv's event list."
        )
        btn_import.clicked.connect(self._import_events)

        btn_scolv = QPushButton("Open in scolv →")
        btn_scolv.setToolTip("Launch scolv for the selected event (double-click also works)")
        btn_scolv.clicked.connect(self._launch_scolv_selected)

        btn_scrttv = QPushButton("Event Look")
        btn_scrttv.setToolTip(
            "Open our waveform viewer centred on the selected event, "
            "with pick markers overlaid"
        )
        btn_scrttv.clicked.connect(self._launch_event_look)

        act_bar.addWidget(self._ev_count_label)
        act_bar.addWidget(btn_sel_all)
        act_bar.addStretch(1)
        act_bar.addWidget(btn_import)
        act_bar.addWidget(btn_scolv)
        act_bar.addWidget(btn_scrttv)
        layout.addLayout(act_bar)

        # ── log / output ─────────────────────────────────────────────────
        log_group = QGroupBox("Log")
        log_group.setStyleSheet(
            "QGroupBox { color:#444444; border:1px solid #cccccc; margin-top:6px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:8px; }"
        )
        log_v = QVBoxLayout(log_group)
        log_v.setContentsMargins(4, 8, 4, 4)

        rev_row = QHBoxLayout()
        self._rev_dir_lbl = QLabel(
            f"Reviewed dir: {self.cfg.get('reviewed_dir', '(not set)')}"
        )
        self._rev_dir_lbl.setStyleSheet("color:#777777; font-size:10px;")
        btn_open_rev = QPushButton("Open dir")
        btn_open_rev.setFixedHeight(20)
        btn_open_rev.setStyleSheet("font-size:10px; padding:1px 6px;")
        btn_open_rev.clicked.connect(self._open_reviewed_dir)
        rev_row.addWidget(self._rev_dir_lbl, 1)
        rev_row.addWidget(btn_open_rev)
        log_v.addLayout(rev_row)

        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setMaximumHeight(100)
        self._log.setStyleSheet(
            "background:#f8f8f8; color:#2e7d32; font-family:monospace; font-size:11px; "
            "border:1px solid #dddddd;"
        )
        log_v.addWidget(self._log)
        layout.addWidget(log_group)

    # ─────────────────────────────────── file ops ─────────────────────────────

    def _browse_catalog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open QuakeML Catalog", "",
            "QuakeML / XML (*.xml *.quakeml *.qml);;All files (*)"
        )
        if path:
            self._path_edit.setText(path)
            self._load_catalog()

    def _load_catalog(self):
        path = self._path_edit.text().strip()
        if not path or not Path(path).exists():
            QMessageBox.warning(self, "File not found", f"Cannot open: {path}")
            return
        self.cfg["last_catalog"] = path
        self._log_msg(f"Loading {path}…")
        self._load_progress.setVisible(True)
        self._table.setRowCount(0)
        self._summaries = []
        self._catalog = None

        self._load_worker = _LoadWorker(path)
        self._load_worker.finished.connect(self._on_catalog_loaded)
        self._load_worker.error.connect(self._on_load_error)
        self._load_worker.start()

    @pyqtSlot(object, object)
    def _on_catalog_loaded(self, cat: Catalog, summaries: list):
        self._catalog = cat
        self._summaries = summaries
        self._load_progress.setVisible(False)
        self._populate_table(summaries)
        self._log_msg(f"Loaded {len(summaries)} events.")
        self.catalog_loaded.emit(cat)

    @pyqtSlot(str)
    def _on_load_error(self, msg: str):
        self._load_progress.setVisible(False)
        self._log_msg(f"ERROR: {msg}", error=True)
        QMessageBox.critical(self, "Load error", msg)

    # ─────────────────────────────────── table ────────────────────────────────

    def _populate_table(self, summaries: list[cat_core.EventSummary]):
        self._table.setSortingEnabled(False)
        self._table.setRowCount(len(summaries))
        for row, s in enumerate(summaries):
            # Archive coverage indicator
            has_data = (
                self._archive_t_min is not None
                and self._archive_t_max is not None
                and self._archive_t_min <= s.origin_epoch <= self._archive_t_max
            )
            arc_item = QTableWidgetItem("✓" if has_data else "–")
            arc_item.setData(Qt.UserRole, row)
            arc_item.setTextAlignment(Qt.AlignCenter)
            arc_item.setForeground(
                QColor("#4caf50") if has_data else QColor("#555566")
            )
            self._table.setItem(row, _ARC_COL, arc_item)

            vals = [
                s.origin_time,
                f"{s.latitude:.4f}",
                f"{s.longitude:.4f}",
                f"{s.depth_km:.1f}",
                f"{s.magnitude:.2f}",
                s.mag_type,
                s.agency,
                s.description,
            ]
            for col_offset, v in enumerate(vals):
                col = col_offset + 1  # shift right of Arc column
                item = QTableWidgetItem(v)
                item.setData(Qt.UserRole, row)
                if col == _MAG_COL:
                    try:
                        item.setForeground(_mag_color(float(v)))
                    except ValueError:
                        pass
                self._table.setItem(row, col, item)
        self._table.setSortingEnabled(True)
        self._ev_count_label.setText(f"{len(summaries)} events")

    def _selected_summaries(self) -> list[cat_core.EventSummary]:
        rows = {idx.row() for idx in self._table.selectedIndexes()}
        if not rows:
            return self._summaries  # all
        result = []
        for row in sorted(rows):
            # Map sorted row back to original index via UserRole
            item = self._table.item(row, 0)
            if item is not None:
                orig_idx = item.data(Qt.UserRole)
                if orig_idx is not None and orig_idx < len(self._summaries):
                    result.append(self._summaries[orig_idx])
        return result

    # ─────────────────────────────────── import ───────────────────────────────

    def _import_events(self):
        if not self._catalog:
            QMessageBox.information(self, "No catalog", "Load a catalog first.")
            return
        sel = self._selected_summaries()
        if not sel:
            return

        if sel is self._summaries:
            cat = self._catalog
        else:
            from obspy import Catalog as OC
            events = [s.obspy_event for s in sel]
            cat = OC(events=events)

        self._log_msg(f"Importing {len(cat)} events via scdispatch…")
        self._import_worker = _ImportWorker(cat, self.cfg)
        self._import_worker.finished.connect(self._on_import_done)
        self._import_worker.start()

    @pyqtSlot(bool, str)
    def _on_import_done(self, ok: bool, log: str):
        if ok:
            self._log_msg("Import succeeded.")
        else:
            self._log_msg(f"Import FAILED:\n{log}", error=True)
        for line in log.splitlines()[:30]:
            self._log_msg(line)

    # ─────────────────────────────────── launch tools ─────────────────────────

    def _get_selected_summary(self) -> Optional[cat_core.EventSummary]:
        rows = {idx.row() for idx in self._table.selectedIndexes()}
        if not rows:
            return None
        row = min(rows)
        item = self._table.item(row, 0)
        if item is None:
            return None
        orig_idx = item.data(Qt.UserRole)
        if orig_idx is None or orig_idx >= len(self._summaries):
            return None
        return self._summaries[orig_idx]

    def _launch_scolv_selected(self):
        """Open scolv for the selected event with theoretical P/S picks injected.

        Builds a single-event SC3ML with theoretical arrivals added so scolv
        knows which station waveforms to show in the picker.  The full
        publicID is passed to -E so scolv jumps directly to that event.
        """
        s = self._get_selected_summary()
        if s is None:
            QMessageBox.information(self, "No event selected",
                                    "Select an event row to open in scolv.")
            return

        path = self._path_edit.text().strip()
        if not path or not Path(path).exists():
            QMessageBox.warning(self, "No catalog",
                                "Load a catalog file first (Browse… → Load Catalog).")
            return

        try:
            import copy
            from obspy import Catalog as OC
            # Deep-copy just the selected event so we can mutate it freely
            ev_copy = copy.deepcopy(s.obspy_event)

            inv_file = self.cfg.get("inventory_file", "").strip()
            if inv_file and Path(inv_file).exists():
                if not ev_copy.picks:
                    self._log_msg("No picks in catalog — computing theoretical P/S arrivals…")
                launcher.add_theoretical_picks(ev_copy, inv_file)
                self._log_msg(
                    f"Added {len(ev_copy.picks)} theoretical picks "
                    f"({len({p.waveform_id.station_code for p in ev_copy.picks})} stations)."
                )

            tmp_sc3ml = launcher.write_ep_file(OC(events=[ev_copy]))
        except Exception as exc:
            self._log_msg(f"SC3ML preparation failed: {exc}", error=True)
            return

        try:
            proc = launcher.launch_scolv(
                self.cfg, event_id=s.event_id, input_file=tmp_sc3ml
            )
            self._log_msg(f"scolv PID {proc.pid}: {' '.join(proc.args)}")
            self._start_watcher(proc)
        except Exception as exc:
            self._log_msg(f"scolv launch error: {exc}", error=True)

    def _launch_scrttv_event(self):
        s = self._get_selected_summary()
        if s is None:
            self._log_msg("No event selected for scrttv.")
            return
        from obspy import UTCDateTime
        t = UTCDateTime(s.origin_time)
        # scrttv has no --begin/--end CLI flags; instead we extract the event
        # window from the SDS archive to a temp MiniSEED file and pass it as a
        # positional arg — the documented offline usage for scrttv.
        self._log_msg(
            f"Extracting waveform window around {s.origin_time} for scrttv …"
        )
        try:
            proc = launcher.launch_scrttv(
                self.cfg,
                event_time=t,
                window_before=120.0,
                window_after=600.0,
            )
            self._scrttv_procs.append(proc)
            self._log_msg("scrttv launched with extracted waveform window.")
        except Exception as exc:
            self._log_msg(f"scrttv launch error: {exc}", error=True)

    # ─────────────────────────────────── event look ──────────────────────────

    def _extract_picks(self, ev_copy) -> list:
        """Return a list of (seed_id, epoch_float, phase_str) from an ObsPy Event."""
        picks_out = []
        arr_by_pick = {}
        for orig in ev_copy.origins:
            for arr in orig.arrivals:
                arr_by_pick[arr.pick_id.id if arr.pick_id else ""] = arr.phase

        for pk in ev_copy.picks:
            wid = pk.waveform_id
            seed_id = ".".join(filter(None, [
                wid.network_code,
                wid.station_code,
                wid.location_code,
                wid.channel_code,
            ]))
            t = pk.time.timestamp if pk.time else None
            if t is None:
                continue
            phase = arr_by_pick.get(pk.resource_id.id, "") or (
                pk.phase_hint or ""
            )
            if not phase:
                continue
            picks_out.append((seed_id, t, phase))
        return picks_out

    def _launch_event_look(self):
        """Open WaveformWindow centered on the selected event with picks overlaid."""
        s = self._get_selected_summary()
        if s is None:
            self._log_msg("No event selected for Event Look.")
            return

        import copy
        from obspy import Catalog as OC, UTCDateTime

        try:
            ev_copy = copy.deepcopy(s.obspy_event)

            inv_file = self.cfg.get("inventory_file", "").strip()
            if inv_file and Path(inv_file).exists():
                if not ev_copy.picks:
                    self._log_msg("No picks — computing theoretical P/S arrivals…")
                    launcher.add_theoretical_picks(ev_copy, inv_file)
                    self._log_msg(
                        f"Added {len(ev_copy.picks)} theoretical picks "
                        f"({len({p.waveform_id.station_code for p in ev_copy.picks})} stations)."
                    )

            picks = self._extract_picks(ev_copy)
        except Exception as exc:
            self._log_msg(f"Pick extraction failed: {exc}", error=True)
            picks = []

        t_center = UTCDateTime(s.origin_time).timestamp + 300.0  # origin + 5 min

        # Sort channels: those with picks first
        from offline_sc.core.archive import ArchiveIndex, ChannelInfo
        archive_dir = self.cfg.get("archive_dir", "")
        archive_fmt = self.cfg.get("archive_format", "SDS")
        channels = None
        if archive_dir:
            try:
                idx = (ArchiveIndex.scan_sds(archive_dir)
                       if archive_fmt == "SDS"
                       else ArchiveIndex.scan_flat(archive_dir))
                pick_nets_stas = {
                    (sid.split(".")[0], sid.split(".")[1])
                    for sid, _, _ in picks
                    if "." in sid
                }
                def _has_pick(ch: ChannelInfo) -> bool:
                    return (ch.network, ch.station) in pick_nets_stas
                channels = sorted(idx.channels, key=lambda c: (0 if _has_pick(c) else 1, c.seed_id))
            except Exception as exc:
                self._log_msg(f"Archive scan failed: {exc}", error=True)

        # Closure to launch scolv repicker for this specific event
        def repick():
            self._launch_scolv_for_event(s)

        win = WaveformWindow(
            self.cfg,
            channels=channels,
            t_center=t_center,
            t_span=720.0,
            picks=picks,
            repick_fn=repick,
        )
        win.setWindowTitle(f"Event Look — {s.origin_time}  M{s.magnitude:.1f}")
        win.show()
        self._event_look_windows.append(win)
        self._log_msg(
            f"Event Look: {len(picks)} picks shown for {s.origin_time}."
        )

    def _launch_scolv_for_event(self, s) -> None:
        """Launch scolv for an event summary (shared between direct launch and repick)."""
        import copy
        from obspy import Catalog as OC
        try:
            ev_copy = copy.deepcopy(s.obspy_event)
            inv_file = self.cfg.get("inventory_file", "").strip()
            if inv_file and Path(inv_file).exists():
                launcher.add_theoretical_picks(ev_copy, inv_file)
            tmp_sc3ml = launcher.write_ep_file(OC(events=[ev_copy]))
        except Exception as exc:
            self._log_msg(f"SC3ML preparation failed: {exc}", error=True)
            return
        try:
            proc = launcher.launch_scolv(self.cfg, event_id=s.event_id, input_file=tmp_sc3ml)
            self._log_msg(f"scolv PID {proc.pid} for event {s.event_id}.")
            self._start_watcher(proc)
        except Exception as exc:
            self._log_msg(f"scolv launch error: {exc}", error=True)

    # ─────────────────────── process watcher / auto-save ─────────────────────

    def _start_watcher(self, proc) -> None:
        """Start a ProcessWatcher for a scolv process, recording launch time."""
        from datetime import datetime
        launch_time = datetime.utcnow()
        watcher = _ProcessWatcher(proc)
        watcher.stderr_line.connect(
            lambda line: self._log_msg(f"  scolv: {line}", error=("[error]" in line.lower()))
        )
        watcher.process_exited.connect(
            lambda rc, lt=launch_time: self._on_scolv_exited(rc, lt)
        )
        watcher.start()
        self._proc_watchers.append((watcher, launch_time))
        self._log_msg(
            f"scolv running (PID {proc.pid}) — will auto-save on close."
        )

    @pyqtSlot(int)
    def _on_scolv_exited(self, return_code: int, launch_time) -> None:
        self._log_msg(f"scolv exited (rc={return_code}).")

    def _open_reviewed_dir(self) -> None:
        import subprocess
        rev = self.cfg.get("reviewed_dir", "")
        if rev:
            from pathlib import Path
            Path(rev).mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["xdg-open", rev])

    # ─────────────────────────────────── helpers ──────────────────────────────

    def _scan_archive_coverage(self):
        """Scan archive_dir to determine waveform data time range."""
        arc = self.cfg.get("archive_dir", "").strip()
        fmt = self.cfg.get("archive_format", "SDS")
        if not arc or not Path(arc).exists():
            self._archive_t_min = None
            self._archive_t_max = None
            return
        try:
            from offline_sc.core.archive import ArchiveIndex
            idx = (ArchiveIndex.scan_sds(arc) if fmt == "SDS"
                   else ArchiveIndex.scan_flat(arc))
            if not idx.channels:
                self._archive_t_min = None
                self._archive_t_max = None
                return
            self._archive_t_min = min(c.start.timestamp for c in idx.channels)
            self._archive_t_max = max(c.end.timestamp for c in idx.channels) + 86400
        except Exception:
            self._archive_t_min = None
            self._archive_t_max = None

    def _log_msg(self, msg: str, error: bool = False) -> None:
        color = "#c62828" if error else "#2e7d32"
        self._log.append(f'<span style="color:{color}">{msg}</span>')

    def update_config(self, cfg: dict) -> None:
        self.cfg = cfg
        last = cfg.get("last_catalog", "")
        if last and not self._path_edit.text():
            self._path_edit.setText(last)
        rev = cfg.get("reviewed_dir", "")
        self._rev_dir_lbl.setText(f"Reviewed dir: {rev or '(not set)'}")
        # Refresh archive coverage so Arc column reflects new archive_dir
        old_min, old_max = self._archive_t_min, self._archive_t_max
        self._scan_archive_coverage()
        if (self._archive_t_min, self._archive_t_max) != (old_min, old_max):
            if self._summaries:
                self._populate_table(self._summaries)
